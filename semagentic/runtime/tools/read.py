"""ReadFiles tool.

Reads a text file (optional 1-indexed ``offset`` + ``limit`` slice) or, for
image files, returns an inline base64 image block so vision-capable models
see the pixels. Image MIME is decided by magic-byte sniffing, not the
extension (a ``.png`` that actually holds JPEG bytes is a real failure mode
that providers 400 on). Paths are sandbox-checked.

Where the original auto-downscales oversized images, this port skips
re-encoding to stay dependency-free and instead refuses images over the
5 MB cap with an actionable message.
"""

from __future__ import annotations

import base64
import os

from ..errors import ToolError
from ..workspace_path import WorkspacePath
from ..types import ImageBlock, ImageSource, TextBlock, ToolResultContent
from . import Tool, opt_int, req_str

MAX_IMAGE_BYTES = 5 * 1024 * 1024
MAX_TEXT_BYTES = 100 * 1024 * 1024
_IMAGE_EXTS = {".png", ".jpg", ".jpeg", ".webp", ".gif"}


def _sniff_image_mime(b: bytes):
    if b.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if b.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if b.startswith(b"GIF87a") or b.startswith(b"GIF89a"):
        return "image/gif"
    if len(b) >= 12 and b[0:4] == b"RIFF" and b[8:12] == b"WEBP":
        return "image/webp"
    return None


class ReadTool(Tool):
    name = "ReadFiles"
    description = (
        "Read the contents of a file. Optional `offset` (1-indexed line) and "
        "`limit` (max lines) select a slice; omit for the whole file. Image "
        "files (.png/.jpg/.jpeg/.webp/.gif) are returned as inline multimodal "
        "content so vision-capable models can see the pixels."
    )

    def parallelizable(self) -> bool:
        return True

    def input_schema(self) -> dict:
        return {
            "type": "object",
            "properties": {
                "path": {"type": "string", "description": "Absolute path to the file"},
                "offset": {"type": "integer", "description": "Start line (1-indexed) — text only"},
                "limit": {"type": "integer", "description": "Max number of lines — text only"},
            },
            "required": ["path"],
        }

    def call(self, input: dict) -> str:
        path = WorkspacePath.check(req_str(input, "path"))
        if path.suffix.lower() in _IMAGE_EXTS:
            raise ToolError(
                f"{path} is an image; invoke ReadFiles via the agent loop for the image branch"
            )
        if not path.exists():
            raise ToolError(f"read {path}: no such file")
        size = path.stat().st_size
        if size > MAX_TEXT_BYTES:
            raise ToolError(
                f"{path} is {size} bytes — over the {MAX_TEXT_BYTES}-byte cap. "
                f"Use `offset` + `limit` to read a slice."
            )
        try:
            contents = path.read_text(encoding="utf-8", errors="replace")
        except OSError as e:
            raise ToolError(f"read {path}: {e}")

        offset = opt_int(input, "offset", 0) or 0
        limit = opt_int(input, "limit", None)
        if offset == 0 and limit is None:
            return contents
        lines = contents.splitlines()
        start = max(offset - 1, 0)
        start = min(start, len(lines))
        end = min(start + limit, len(lines)) if limit is not None else len(lines)
        return "\n".join(lines[start:end])

    def call_multimodal(self, input: dict) -> ToolResultContent:
        path = WorkspacePath.check(req_str(input, "path"))
        if path.suffix.lower() not in _IMAGE_EXTS:
            return ToolResultContent.text(self.call(input))
        if not path.exists():
            raise ToolError(f"read image {path}: no such file")
        data = path.read_bytes()
        mime = _sniff_image_mime(data)
        if mime is None:
            raise ToolError(
                f"{path}: bytes don't match any supported image format (PNG/JPEG/WebP/GIF)"
            )
        if len(data) > MAX_IMAGE_BYTES:
            raise ToolError(
                f"{path} is {len(data)} bytes — over the {MAX_IMAGE_BYTES}-byte image cap; "
                f"pre-resize it (this port doesn't auto-downscale)."
            )
        b64 = base64.b64encode(data).decode("ascii")
        summary = f"image: {os.path.basename(path)} · {(len(data) + 512) // 1024} KB · {mime}"
        return ToolResultContent.blocks(
            [ImageBlock(source=ImageSource(media_type=mime, data=b64)), TextBlock(text=summary)]
        )
