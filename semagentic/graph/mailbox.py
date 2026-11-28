"""One node's inbox and outbox, and the copy that crosses an edge.

Both sides of the boundary use this class, for different halves of it. The
runtime reads its inbox and writes its outbox, which are both inside the one
workspace it can see. The supervisor reads a producer's outbox and delivers into
a consumer's inbox — it is the only process that can hold two workspaces at once,
and that is the whole of how an edge is traversed. No sandbox ever addresses
another (architecture §1.5, §1.6 rule 4).

**Delivery copies.** The producer keeps its outbox as the record of what it
produced, and each consumer gets a copy of its own. That is also what makes
fan-out ordinary rather than special: delivering one envelope to three consumers
is three copies, and none of them can affect what another reads.

**A mailbox holds one turn.** A node takes more than one turn in a pass, and what
it is handed each time is that turn's messages rather than every message that
has ever been queued for it. What is waiting beyond the one it took stays in the
supervisor's queue, outside every workspace.
"""

from __future__ import annotations

from pathlib import Path
from typing import Dict, Iterable, List, Optional

from . import confined
from .envelope import TEXT, Envelope, read_envelopes, write_envelope
from .layout import inbox_dir, outbox_dir


class Mailbox:
    """The mailbox of the node whose workspace this is."""

    def __init__(self, workspace: Path, node: str):
        self.workspace = Path(workspace)
        self.node = node

    # -- reading -----------------------------------------------------------

    def inbox(self, port: str) -> List[Envelope]:
        return read_envelopes(inbox_dir(self.workspace, port), root=self.workspace)

    def inbox_all(self, ports: Iterable[str]) -> Dict[str, List[Envelope]]:
        return {port: self.inbox(port) for port in ports}

    def outbox(self, port: str) -> List[Envelope]:
        return read_envelopes(outbox_dir(self.workspace, port), root=self.workspace)

    def has_output(self, port: str) -> bool:
        """Whether anything at all is waiting on this port — envelope or file.

        Files count, because a file in an outbox is output that has not been
        harvested yet rather than clutter.
        """
        names = confined.regular_files(self.workspace, outbox_dir(self.workspace, port))
        return any(not name.startswith(".") for name in names)

    def text_of(self, envelope: Envelope, port: str, box=inbox_dir) -> str:
        """One envelope's content, from the port directory it is sitting in.

        The port is asked for rather than read off the envelope: an envelope
        records the port it was *produced* on, and an edge exists precisely to
        join two differently named ports.
        """
        return envelope.read_text(box(self.workspace, port), self.workspace)

    # -- writing -----------------------------------------------------------

    def emit(
        self,
        port: str,
        text: str,
        content_type: str = TEXT,
        meta: Optional[dict] = None,
        attachments: Optional[List[str]] = None,
    ) -> Envelope:
        """Produce one message on ``port``.

        The sequence number continues that port's own count, so a node that
        emits twice produces messages a reader can order.
        """
        directory = outbox_dir(self.workspace, port)
        envelope = Envelope.new(
            node=self.node,
            port=port,
            seq=self._next_seq(directory),
            text=text,
            content_type=content_type,
            meta=meta,
            attachments=attachments,
        )
        write_envelope(directory, envelope, root=self.workspace)
        return envelope

    def deliver(self, envelope: Envelope, port: str, payload: Optional[bytes] = None) -> Envelope:
        """Put a copy of ``envelope`` in this node's ``port`` inbox.

        ``payload`` is the bytes of its payload file, read by the caller from
        wherever the envelope was, under the root that caller trusts there; an
        envelope carrying its content inline has none. The copy keeps the
        original id, sequence number and origin: a consumer
        with two producers on one port needs to be able to tell whose work it is
        reading, and renumbering here would throw away the order the producer
        emitted in.
        """
        directory = inbox_dir(self.workspace, port)
        copy = Envelope(
            id=envelope.id,
            node=envelope.node,
            port=envelope.port,
            seq=envelope.seq,
            created_at=envelope.created_at,
            content_type=envelope.content_type,
            text=envelope.text,
            file=envelope.file,
            meta=dict(envelope.meta),
            attachments=list(envelope.attachments),
            media=list(envelope.media),
        )
        write_envelope(directory, copy, payload=payload, root=self.workspace)
        return copy

    # -- harvesting --------------------------------------------------------

    def harvest(self, ports: Iterable[str]) -> Dict[str, List[Envelope]]:
        """Read the outbox, turning anything loose in it into an envelope.

        ``Emit`` is the structured way to produce a message and validates the
        port. It is not the only way work leaves a node: a shell command
        redirecting into ``outbox/<port>/`` or a ``WriteFiles`` to a path there is a
        node producing something, and refusing to carry it would mean a node's
        real output depended on which tool it happened to use.

        A file already referenced by an envelope is that envelope's payload and
        is left alone; anything else becomes an envelope naming it. Only
        regular files count: a symlink is left where it is and carries nothing.
        """
        harvested: Dict[str, List[Envelope]] = {}
        for port in ports:
            directory = outbox_dir(self.workspace, port)
            envelopes = read_envelopes(directory, root=self.workspace)
            spoken_for = {e.basename() + ".json" for e in envelopes}
            spoken_for.update(e.file for e in envelopes if e.file)

            for name in confined.regular_files(self.workspace, directory):
                if name.startswith(".") or name in spoken_for:
                    continue
                envelopes.append(self._wrap(directory, port, directory / name))
            harvested[port] = envelopes
        return harvested

    def _wrap(self, directory: Path, port: str, path: Path) -> Envelope:
        """Turn a file the node left in its outbox into a message from it."""
        envelope = Envelope.new(
            node=self.node,
            port=port,
            seq=self._next_seq(directory),
            content_type=_content_type_for(path),
            file=path.name,
            meta={"harvested": True, "filename": path.name},
        )
        # The payload is already in place under its own name, so this writes the
        # envelope beside it rather than copying the bytes a second time.
        write_envelope(directory, envelope, root=self.workspace)
        return envelope

    # -- helpers -----------------------------------------------------------

    def _next_seq(self, directory: Path) -> int:
        return len(read_envelopes(directory, root=self.workspace)) + 1


_CONTENT_TYPES = {
    ".md": "text/markdown",
    ".txt": TEXT,
    ".json": "application/json",
    ".csv": "text/csv",
    ".html": "text/html",
    ".py": "text/x-python",
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
}


def _content_type_for(path: Path) -> str:
    return _CONTENT_TYPES.get(path.suffix.lower(), "application/octet-stream")
