"""Images in a conversation: what one is, and how a message names one.

An image is made in a node, or returned to it by a tool, as a file in the
node's workspace. A message names it in ``Emit``'s attachments, and the
supervisor stores it once in the conversation's folder, outside every mount,
under the SHA-256 of its bytes. From there on only the reference moves: the
message's text names it as ``media:<sha256>``, and so does each copy of the
message an edge delivers.

Only PNG, JPEG, WebP and GIF are accepted, and the type is read from the file's
first bytes rather than from its name. SVG is not accepted at all, because it
can carry script.

The runtime and the supervisor both import this, so it lives here.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Optional

# The folder an image lives in: in a node's workspace, where a tool's image is
# saved, and in a conversation's folder, where the supervisor keeps each one.
MEDIA_DIR = "media"

# What names a stored image in a message's text.
REF_PREFIX = "media:"

# The largest image carried. Telegram and Discord both refuse an upload above
# 10 MB, and an image no channel can send is not one worth storing.
MAX_IMAGE_BYTES = 10 * 1024 * 1024

# The accepted types, and the extension each is stored under.
IMAGE_EXTENSIONS = {
    "image/png": ".png",
    "image/jpeg": ".jpg",
    "image/webp": ".webp",
    "image/gif": ".gif",
}

_MEDIA_ID = re.compile(r"^[0-9a-f]{64}$")


def sniff_image(data: bytes) -> Optional[str]:
    """The type of the image ``data`` holds, from its first bytes, or ``None`` if it is not one."""
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if data.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if data.startswith((b"GIF87a", b"GIF89a")):
        return "image/gif"
    if len(data) >= 12 and data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "image/webp"
    return None


def is_media_id(value: object) -> bool:
    """Whether ``value`` is the id of a stored image: 64 lowercase hex digits."""
    return isinstance(value, str) and bool(_MEDIA_ID.match(value))


def media_ref(media_id: str) -> str:
    return REF_PREFIX + media_id


def ref_id(value: str) -> Optional[str]:
    """The image id ``value`` names, when it is a ``media:<id>`` reference."""
    if not value.startswith(REF_PREFIX):
        return None
    media_id = value[len(REF_PREFIX):]
    return media_id if is_media_id(media_id) else None


def media_filename(media_id: str, content_type: str) -> str:
    """The name a stored image has in a conversation's media folder."""
    return media_id + IMAGE_EXTENSIONS[content_type]


@dataclass(frozen=True)
class Attachment:
    """One stored image a message carries."""

    id: str
    content_type: str
    size: int
    alt: str = ""

    def to_dict(self) -> dict:
        return {"id": self.id, "content_type": self.content_type, "size": self.size, "alt": self.alt}

    @staticmethod
    def from_dict(data: object) -> Optional["Attachment"]:
        """The attachment ``data`` describes, or ``None`` when it is not a well-formed one."""
        if not isinstance(data, dict):
            return None
        media_id = data.get("id")
        content_type = data.get("content_type")
        size = data.get("size")
        if not is_media_id(media_id) or content_type not in IMAGE_EXTENSIONS:
            return None
        if not isinstance(size, int) or isinstance(size, bool) or size < 0:
            return None
        alt = data.get("alt")
        return Attachment(media_id, content_type, size, alt if isinstance(alt, str) else "")


# A markdown image or link whose target is a stored image.
_MEDIA_LINK = re.compile(r'(!?)\[([^\]]*)\]\(\s*' + re.escape(REF_PREFIX) + r'[0-9a-f]{64}(?:\s+"[^"]*")?\s*\)')


def without_media_links(text: str) -> str:
    """``text`` with each image it shows taken out, and each link to one left as its words.

    For a chat service, which is sent the images themselves beside the text: a
    ``media:`` address means nothing there, and an image left in would show as
    markdown.
    """
    stripped = _MEDIA_LINK.sub(lambda m: "" if m.group(1) else m.group(2), text)
    # A line that held only an image is left blank, and blank lines are folded.
    return re.sub(r"\n{3,}", "\n\n", stripped).strip()
