"""Google's Gemini Live API.

On this API a non-blocking tool call does not stop what the model is saying, and text
sent as ``realtimeInput.text`` does not cut it off, where ``clientContent`` would.

Only models where tool calls can be non-blocking are served here. On one where they
cannot, the model would say nothing until each answer arrived.
"""

from __future__ import annotations

from typing import List

from ..types import Message, Role, ToolDef
from . import (
    Audio,
    Heard,
    Interrupted,
    LiveEvent,
    LiveProvider,
    MoveConnection,
    Ready,
    Said,
    ToolCall,
    TurnComplete,
)

# How much of the node's memory a call starts with. The context is 128k tokens, and
# this leaves most of it for the call.
_SEED_CHARS = 200_000

# What this API's function schemas accept out of JSON Schema. Anything else is refused.
_SCHEMA_KEYS = {
    "type", "format", "description", "nullable", "enum", "items", "properties", "required",
    "minimum", "maximum", "minItems", "maxItems", "anyOf",
}


def gemini_schema(schema: dict) -> dict:
    """``schema``, in the subset of JSON Schema this API's function declarations take."""
    kept = {key: value for key, value in schema.items() if key in _SCHEMA_KEYS}
    kinds = kept.get("type")
    if isinstance(kinds, list):
        named = [kind for kind in kinds if kind != "null"]
        kept["type"] = named[0] if named else "string"
        if "null" in kinds:
            kept["nullable"] = True
    if isinstance(kept.get("properties"), dict):
        kept["properties"] = {name: gemini_schema(value) for name, value in kept["properties"].items()}
    if isinstance(kept.get("items"), dict):
        kept["items"] = gemini_schema(kept["items"])
    if isinstance(kept.get("anyOf"), list):
        kept["anyOf"] = [gemini_schema(value) for value in kept["anyOf"]]
    return kept


def _declaration(tool: ToolDef) -> dict:
    # Said rather than left as the default, because Google's own pages disagree on it.
    declared = {"name": tool.name, "description": tool.description, "behavior": "NON_BLOCKING"}
    schema = gemini_schema(tool.input_schema or {})
    # This API refuses an object with no properties.
    if schema.get("properties"):
        declared["parameters"] = schema
    return declared


def seed_turns(history: List[Message], limit: int = _SEED_CHARS) -> List[dict]:
    """The latest of ``history`` as this API's turns: text only, roles alternating, starting with the user."""
    kept: List[Message] = []
    used = 0
    for message in reversed(history):
        text = message.text()
        if not text:
            continue
        used += len(text)
        if used > limit:
            break
        kept.append(message)
    kept.reverse()

    turns: List[dict] = []
    for message in kept:
        role = "user" if message.role is Role.USER else "model"
        if turns and turns[-1]["role"] == role:
            turns[-1]["parts"].append({"text": message.text()})
        elif turns or role == "user":
            turns.append({"role": role, "parts": [{"text": message.text()}]})
    return turns


class GeminiLive(LiveProvider):
    name = "gemini"
    label = "Google's Gemini API"
    prefixes = ("gemini-3.8-live",)
    input_rate = 16000
    output_rate = 24000

    def __init__(self, model, voice):
        super().__init__(model, voice)
        self._handle = ""
        self._seed: List[dict] = []

    def opening(self, system: str, tools: List[ToolDef], history: List[Message]) -> List[dict]:
        config: dict = {"responseModalities": ["AUDIO"]}
        if self.voice.voice_name:
            config["speechConfig"] = {"voiceConfig": {"prebuiltVoiceConfig": {"voiceName": self.voice.voice_name}}}
        setup: dict = {
            "model": f"models/{self.model}",
            "generationConfig": config,
            "systemInstruction": {"parts": [{"text": system}]},
            "inputAudioTranscription": {},
            "outputAudioTranscription": {},
            # Without this an audio session ends after 15 minutes.
            "contextWindowCompression": {"slidingWindow": {}},
            "sessionResumption": {"handle": self._handle} if self._handle else {},
        }
        if tools:
            setup["tools"] = [{"functionDeclarations": [_declaration(tool) for tool in tools]}]
        # The API then waits for the history before the call starts, so this is
        # asked for only when there is some. A resumed session already has it.
        self._seed = [] if self._handle else seed_turns(history)
        if self._seed:
            setup["historyConfig"] = {"initialHistoryInClientContent": True}
        return [{"setup": setup}]

    def once_ready(self) -> List[dict]:
        seed, self._seed = self._seed, []
        return [{"clientContent": {"turns": seed, "turnComplete": True}}] if seed else []

    def audio(self, data: str) -> dict:
        return {"realtimeInput": {"audio": {"data": data, "mimeType": f"audio/pcm;rate={self.input_rate}"}}}

    def text(self, text: str) -> dict:
        return {"realtimeInput": {"text": text}}

    def tool_result(self, call_id: str, name: str, text: str, is_error: bool) -> dict:
        response = {
            "id": call_id,
            "name": name,
            "response": {"error": text} if is_error else {"output": text},
        }
        if "extended-thinking" not in self.model:
            # A message going out is nothing to speak about. A failed one is, when
            # the model next stops talking. The extended-thinking models close the
            # session over this field.
            response["scheduling"] = "WHEN_IDLE" if is_error else "SILENT"
        return {"toolResponse": {"functionResponses": [response]}}

    def read(self, message: dict) -> List[LiveEvent]:
        events: List[LiveEvent] = []
        if "setupComplete" in message:
            events.append(Ready())
        content = message.get("serverContent")
        if isinstance(content, dict):
            events.extend(self._read_content(content))
        call = message.get("toolCall")
        if isinstance(call, dict):
            for raw in call.get("functionCalls") or []:
                args = raw.get("args")
                events.append(ToolCall(str(raw.get("id") or ""), str(raw.get("name") or ""), args if isinstance(args, dict) else {}))
        update = message.get("sessionResumptionUpdate")
        if isinstance(update, dict) and update.get("resumable") and update.get("newHandle"):
            self._handle = str(update["newHandle"])
        # Without a handle there is nothing to carry on from, so this connection
        # is used for the time it has left.
        if "goAway" in message and self._handle:
            events.append(MoveConnection())
        return events

    def _read_content(self, content: dict) -> List[LiveEvent]:
        events: List[LiveEvent] = []
        heard = (content.get("inputTranscription") or {}).get("text")
        if heard:
            events.append(Heard(str(heard)))
        said = (content.get("outputTranscription") or {}).get("text")
        if said:
            events.append(Said(str(said)))
        for part in (content.get("modelTurn") or {}).get("parts") or []:
            data = (part.get("inlineData") or {}).get("data")
            if data:
                events.append(Audio(data))
        if content.get("interrupted"):
            events.append(Interrupted())
        elif content.get("turnComplete"):
            events.append(TurnComplete())
        return events

    def can_resume(self) -> bool:
        return bool(self._handle)
