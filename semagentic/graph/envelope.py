"""What travels an edge.

An envelope is one message a node produced on one output port: a JSON file, and
optionally a payload file sitting beside it for content that does not belong
inline. It carries where it came from, because a node reading its inbox has to be
able to tell one producer's work from another's when two edges feed the same
port.

**Files rather than a socket.** Two nodes are two sandboxes that must not reach
each other (architecture §1.5, §1.6 rule 4), so nothing here opens a connection.
A producer writes into its own workspace, the supervisor copies across the edge,
and the consumer reads its own workspace. Neither sandbox learns the other
exists, and the only process that touches both is the one outside them both.

**Written whole or not at all.** Every write lands on a temporary name in the
same directory and is then renamed, which is atomic on the platforms this runs
on. A reader that listed a directory mid-write would otherwise pick up a
truncated JSON file and treat a delivery as corrupt.

**Never through a link.** Every read and write goes through
:mod:`semagentic.graph.confined`, below a ``root`` the caller names. A mailbox
is inside a node's mount, which the node can fill with symlinks, and the
supervisor that reads one is not sandboxed.
"""

from __future__ import annotations

import json
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import List, Optional

from ..runtime.errors import GraphError
from . import confined

# What marks a file in a mailbox as an envelope rather than something a node
# wrote there itself. Harvesting reads the difference (see ``Mailbox.harvest``),
# so it has to be something a loose file will not have by accident.
MARKER = "semagentic.envelope/1"

TEXT = "text/plain"


def _now() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


@dataclass
class Envelope:
    """One message on one port.

    ``text`` holds the content inline. ``file`` names a payload file beside this
    envelope instead, for what should not be inlined — anything binary, or large
    enough that a reader wants to open it rather than parse it out of JSON.

    ``attachments`` are the images the node named when it emitted this: paths
    in its workspace, or ``media:<id>`` references to images it was given.
    ``media`` is what the supervisor stored for them, as
    :class:`~semagentic.graph.media.Attachment` dicts. The supervisor fills
    ``media`` and empties ``attachments`` when it collects the message, so a
    delivered copy carries only references to stored images.
    """

    id: str
    node: str
    port: str
    seq: int
    created_at: str
    content_type: str = TEXT
    text: Optional[str] = None
    file: Optional[str] = None
    meta: dict = field(default_factory=dict)
    attachments: List[str] = field(default_factory=list)
    media: List[dict] = field(default_factory=list)

    @staticmethod
    def new(
        node: str,
        port: str,
        seq: int,
        text: Optional[str] = None,
        content_type: str = TEXT,
        file: Optional[str] = None,
        meta: Optional[dict] = None,
        attachments: Optional[List[str]] = None,
    ) -> "Envelope":
        return Envelope(
            id=uuid.uuid4().hex,
            node=node,
            port=port,
            seq=seq,
            created_at=_now(),
            content_type=content_type,
            text=text,
            file=file,
            meta=dict(meta or {}),
            attachments=list(attachments or []),
        )

    # -- serialization -----------------------------------------------------

    def to_dict(self) -> dict:
        data = {
            "marker": MARKER,
            "id": self.id,
            "from": {"node": self.node, "port": self.port},
            "seq": self.seq,
            "created_at": self.created_at,
            "content_type": self.content_type,
        }
        if self.text is not None:
            data["text"] = self.text
        if self.file is not None:
            data["file"] = self.file
        if self.meta:
            data["meta"] = self.meta
        if self.attachments:
            data["attachments"] = list(self.attachments)
        if self.media:
            data["media"] = list(self.media)
        return data

    @staticmethod
    def from_dict(data: dict) -> "Envelope":
        if not isinstance(data, dict) or data.get("marker") != MARKER:
            raise GraphError("not an envelope", code="graph.envelope.not_envelope")
        origin = data.get("from") or {}
        if not isinstance(origin, dict):
            raise GraphError("an envelope's 'from' must name a node and a port", code="graph.envelope.envelope_must_name_node")
        return Envelope(
            id=str(data.get("id", "")),
            node=str(origin.get("node", "")),
            port=str(origin.get("port", "")),
            seq=int(data.get("seq", 0) or 0),
            created_at=str(data.get("created_at", "")),
            content_type=str(data.get("content_type", TEXT)),
            text=data.get("text"),
            file=data.get("file"),
            meta=data.get("meta") or {},
            attachments=[a for a in data.get("attachments") or [] if isinstance(a, str)],
            media=[m for m in data.get("media") or [] if isinstance(m, dict)],
        )

    # -- reading -----------------------------------------------------------

    def basename(self) -> str:
        """The stem both this envelope's file and its payload file are named from."""
        return f"{self.seq:04d}-{self.id}"

    def payload_path(self, directory: Path) -> Optional[Path]:
        """Where this envelope's payload file is, if it has one.

        ``file`` is a bare name resolved against the directory the envelope was
        read from, never a path. An envelope arrives from another node, so a
        name that could climb out of the mailbox would be that node choosing a
        path in this one's workspace.
        """
        if not self.file:
            return None
        return directory / Path(self.file).name

    def read_payload(self, directory: Path, root: Path) -> Optional[bytes]:
        """The bytes of this envelope's payload file in ``directory``, or ``None`` without one.

        ``root`` is the folder the caller trusts above ``directory``: no link
        between the two, nor the payload itself, is followed.
        """
        path = self.payload_path(directory)
        if path is None:
            return None
        try:
            return confined.read_bytes(root, path)
        except OSError as e:
            raise GraphError(f"could not read the payload of envelope {self.id} at {path}: {e}", code="graph.envelope.could_not_read_payload")

    def read_text(self, directory: Path, root: Path) -> str:
        """This envelope's content as text, from wherever it is held."""
        if self.text is not None:
            return self.text
        payload = self.read_payload(directory, root)
        return "" if payload is None else payload.decode("utf-8", errors="replace")

    def summary(self, directory: Path, root: Path, limit: int = 400) -> str:
        """A short rendering, for telling a node what is waiting for it."""
        body = self.read_text(directory, root).strip()
        if len(body) <= limit:
            return body
        return body[:limit] + f"… (+{len(body) - limit} more characters)"


# -- files -----------------------------------------------------------------


def write_envelope(directory: Path, envelope: Envelope, payload: Optional[bytes] = None, *, root: Path) -> Path:
    """Write an envelope, and its payload file when there is one, below ``root``.

    The payload is written first: an envelope naming a file that is not there
    yet is a delivery a reader can see and cannot open.
    """
    try:
        if payload is not None:
            name = envelope.file or (envelope.basename() + ".bin")
            envelope.file = Path(name).name
            confined.write_bytes(root, directory / envelope.file, payload)
        confined.write_text(
            root,
            directory / (envelope.basename() + ".json"),
            json.dumps(envelope.to_dict(), indent=2, sort_keys=True) + "\n",
        )
    except OSError as e:
        raise GraphError(f"could not write envelope {envelope.id} to {directory}: {e}", code="graph.envelope.could_not_write_envelope")
    return directory / (envelope.basename() + ".json")


def read_envelope(path: Path, *, root: Path) -> Envelope:
    """Read one envelope below ``root``. Raises :class:`GraphError` if the file is not one."""
    try:
        data = json.loads(confined.read_text(root, path))
    except OSError as e:
        raise GraphError(f"could not read {path}: {e}", code="graph.envelope.could_not_read")
    except json.JSONDecodeError:
        raise GraphError("not an envelope", code="graph.envelope.not_envelope")
    return Envelope.from_dict(data)


def read_envelopes(directory: Path, *, root: Path) -> List[Envelope]:
    """Every envelope in a directory, in the order they were produced.

    Names carry the sequence number first, so sorting by name is sorting by
    order. Anything in the directory that is not an envelope is skipped — a node
    is free to write in its own outbox, and ``Mailbox.harvest`` is what decides
    whether such a file becomes a message.
    """
    found = []
    for name in confined.regular_files(root, directory):
        if not name.endswith(".json"):
            continue
        try:
            found.append(read_envelope(directory / name, root=root))
        except GraphError:
            continue
    return found
