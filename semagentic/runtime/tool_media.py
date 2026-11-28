"""Images a credentialed tool returns, saved where the node can send them.

The gateway holds no workspace, so it hands an image back over the tool socket
and this saves it in the node's own ``media/`` folder. The model is told the
path and not shown the pixels: what it needs to do with a map is send it, and
looking at it would spend its context on an image it did not ask to see. A
node that does want to look can ``ReadFiles`` the file.
"""

from __future__ import annotations

import base64
import binascii
import secrets
from pathlib import Path

from ..graph import confined
from ..graph.media import IMAGE_EXTENSIONS, MEDIA_DIR, sniff_image
from .types import ImageBlock, TextBlock, ToolResultContent
from .workspace_path import WorkspacePath


def save_tool_images(content: ToolResultContent, tool_name: str, can_emit: bool) -> ToolResultContent:
    """``content`` with each image saved under ``media/`` and replaced by a note naming its path."""
    if not content.is_blocks() or not any(isinstance(b, ImageBlock) for b in content.value):
        return content
    stem = tool_name.rsplit("__", 1)[-1] or "image"
    out = []
    for block in content.value:
        if isinstance(block, ImageBlock):
            out.append(TextBlock(_save(block, stem, can_emit)))
        else:
            out.append(block)
    saved = ToolResultContent.text("\n".join(b.text for b in out))
    saved.app = content.app
    return saved


def _save(block: ImageBlock, stem: str, can_emit: bool) -> str:
    try:
        data = base64.b64decode(block.source.data, validate=True)
    except (binascii.Error, ValueError):
        return "[the tool returned an image that could not be decoded]"
    content_type = sniff_image(data)
    if content_type is None:
        return "[the tool returned an image of a type that is not accepted]"
    relative = Path(MEDIA_DIR) / f"{stem}-{secrets.token_hex(4)}{IMAGE_EXTENSIONS[content_type]}"
    root = WorkspacePath.root
    try:
        # Through ``confined``: the node can leave a link at ``media``, and the
        # image goes into the workspace or nowhere.
        confined.make_dirs(root, root / MEDIA_DIR)
        confined.write_bytes(root, root / relative, data)
    except OSError as e:
        return f"[the tool returned an image, and it could not be saved: {e}]"
    path = relative.as_posix()
    note = (
        f"The tool returned an image, saved at {path} ({content_type}, {_size(len(data))}). "
        "You are not shown it."
    )
    if can_emit:
        note += (
            f" To send it with a message, list {path} in Emit's attachments and refer to it in "
            f"the message as ![a short description]({path})."
        )
    return note


def _size(n: int) -> str:
    if n < 1024:
        return f"{n} bytes"
    if n < 1024 * 1024:
        return f"{n / 1024:.0f} KB"
    return f"{n / (1024 * 1024):.1f} MB"
