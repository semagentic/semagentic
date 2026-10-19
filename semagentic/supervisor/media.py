"""A conversation's images: stored once, and named by reference from then on.

When a node's message names images, the supervisor reads each one out of that
node's workspace and stores it in the conversation's ``media/`` folder, beside
``mount/`` and outside every sandbox, under the SHA-256 of its bytes. The
message's text is rewritten to name it as ``media:<sha256>``, and from there on
only that reference moves: a fan-out to three nodes is three messages naming
one file.

**A node may name only an image it was given.** A reference is 64 hex digits,
and without a check it would let a node name any image in the conversation,
which would make an edge a way to read what a node was never sent. So this
keeps, per node, the images it produced or was delivered, and drops any other
reference a message names. The record is a file in the media folder, so it
survives the conversation being frozen and thawed.
"""

from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path, PurePosixPath
from typing import Callable, Dict, List, Optional, Set

from ..graph import confined
from ..graph.envelope import Envelope
from ..graph.media import (
    IMAGE_EXTENSIONS,
    MAX_IMAGE_BYTES,
    Attachment,
    media_filename,
    media_ref,
    ref_id,
    sniff_image,
)

_GIVEN_FILE = "given.json"

# A markdown link or image target: ``[text](target)`` or ``![alt](target "title")``.
_TARGET = re.compile(r'(!?)\[([^\]]*)\]\(\s*([^)\s]+)(\s+"[^"]*")?\s*\)')


class MediaStore:
    """The images of one conversation, in ``root``."""

    def __init__(self, root: Path):
        self.root = Path(root)

    # -- collecting --------------------------------------------------------

    def collect(self, node: str, workspace: Path, envelope: Envelope, warn: Callable[[str], None]) -> None:
        """Store the images ``envelope`` names, and rewrite it to carry references to them.

        ``envelope.attachments`` is what the node named; afterwards it is empty
        and ``envelope.media`` holds what was stored. An attachment that cannot
        be carried is left out, and ``warn`` is told why: the message itself
        still goes, because what it says is the larger part of it.
        """
        if not envelope.attachments:
            return
        given = self._given()
        mine = set(given.get(node, ()))
        stored: List[Attachment] = []
        text = envelope.text
        for entry in envelope.attachments:
            media_id = ref_id(entry)
            if media_id is not None:
                attachment = self._existing(media_id) if media_id in mine else None
                if attachment is None:
                    warn(f"{node} named the image {entry}, which it was not given, so it was left out")
                    continue
            else:
                attachment = self._store(workspace, entry, warn, node)
                if attachment is None:
                    continue
            alt, text = _point_at(text, entry, attachment.id)
            if not any(a.id == attachment.id for a in stored):
                stored.append(Attachment(attachment.id, attachment.content_type, attachment.size, alt))
        envelope.text = text
        envelope.attachments = []
        envelope.media = [a.to_dict() for a in stored]
        self.give(node, [a.id for a in stored])

    def _store(self, workspace: Path, entry: str, warn: Callable[[str], None], node: str) -> Optional[Attachment]:
        relative = PurePosixPath(entry)
        if relative.is_absolute() or ".." in relative.parts or not relative.parts:
            warn(f"{node} named {entry} as an image, which is not a path in its workspace, so it was left out")
            return None
        try:
            # Below the node's workspace and following no link: the node can
            # put one at any of these names.
            data = confined.read_bytes(workspace, Path(workspace).joinpath(*relative.parts), limit=MAX_IMAGE_BYTES)
        except OSError as e:
            warn(f"{node} named {entry} as an image, and it could not be read ({e}), so it was left out")
            return None
        content_type = sniff_image(data)
        if content_type is None:
            warn(f"{node} named {entry} as an image, and it is not a PNG, JPEG, WebP or GIF, so it was left out")
            return None
        media_id = hashlib.sha256(data).hexdigest()
        path = self.root / media_filename(media_id, content_type)
        try:
            confined.make_dirs(self.root.parent, self.root)
            if not path.is_file():
                confined.write_bytes(self.root.parent, path, data)
        except OSError as e:
            warn(f"the image {entry} from {node} could not be stored ({e}), so it was left out")
            return None
        return Attachment(media_id, content_type, len(data))

    def _existing(self, media_id: str) -> Optional[Attachment]:
        found = self.find(media_id)
        if found is None:
            return None
        path, content_type = found
        return Attachment(media_id, content_type, path.stat().st_size)

    # -- who has what ------------------------------------------------------

    def give(self, node: str, ids: List[str]) -> None:
        """Record that ``node`` has these images, so a message of its may name them."""
        if not ids:
            return
        given = self._given()
        held = list(given.get(node, ()))
        for media_id in ids:
            if media_id not in held:
                held.append(media_id)
        given[node] = held
        try:
            confined.make_dirs(self.root.parent, self.root)
            confined.write_text(self.root.parent, self.root / _GIVEN_FILE, json.dumps(given, sort_keys=True))
        except OSError:
            # The images are stored; only a later forward of one would be
            # refused, which is the safe way for this to fail.
            pass

    def _given(self) -> Dict[str, List[str]]:
        try:
            data = json.loads(confined.read_text(self.root.parent, self.root / _GIVEN_FILE))
        except (OSError, ValueError):
            return {}
        if not isinstance(data, dict):
            return {}
        return {
            str(node): [i for i in ids if isinstance(i, str)]
            for node, ids in data.items()
            if isinstance(ids, list)
        }

    def holds(self, node: str) -> Set[str]:
        return set(self._given().get(node, ()))

    # -- reading -----------------------------------------------------------

    def find(self, media_id: str):
        """The stored file for ``media_id`` and its type, or ``None`` when there is none."""
        for content_type in IMAGE_EXTENSIONS:
            path = self.root / media_filename(media_id, content_type)
            if path.is_file() and not path.is_symlink():
                return path, content_type
        return None


def _point_at(text: Optional[str], entry: str, media_id: str):
    """``text`` with each link to ``entry`` pointing at the stored image, and the first one's alt text.

    A target counts when it is ``entry`` itself or ends in ``/entry``, so a
    message that wrote the full path in its sandbox is rewritten too.
    """
    if text is None:
        return "", text
    alt = ""

    def rewrite(match: re.Match) -> str:
        nonlocal alt
        bang, label, target, title = match.group(1), match.group(2), match.group(3), match.group(4) or ""
        if target != entry and not target.endswith("/" + entry) and target != "./" + entry:
            return match.group(0)
        if bang and not alt:
            alt = label
        return f"{bang}[{label}]({media_ref(media_id)}{title})"

    rewritten = _TARGET.sub(rewrite, text)
    return alt, rewritten
