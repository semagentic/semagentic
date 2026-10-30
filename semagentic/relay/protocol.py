"""JSONL frames shared by the supervisor and relay process."""

from __future__ import annotations

import json

from ..runtime.errors import TransportError


def encode_frame(frame: dict) -> str:
    return json.dumps(frame, ensure_ascii=True) + "\n"


def decode_frame(line: str) -> dict:
    try:
        frame = json.loads(line)
    except json.JSONDecodeError as e:
        raise TransportError(f"invalid relay frame: {e}", code="relay.protocol.invalid_relay_frame") from e
    if not isinstance(frame, dict):
        raise TransportError("invalid relay frame: expected object", code="relay.protocol.invalid_relay_frame_expected")
    return frame
