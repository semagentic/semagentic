"""What a client asks of root about a task's source folders: list, upload, index.

A task's sources are ``docs/<task>/``, and each folder directly under it is
one data source: the task's own copy of some files, uploaded from the editor.
An admin may have one indexed, and the task then searches it with
``DocumentSearch`` (:mod:`semagentic.index`).

**A client names a task and a folder, never a path on this machine.** Root
resolves both below the project's ``docs/``, so an upload cannot write
anywhere else and a client cannot have an arbitrary folder indexed.

**Root builds the index and the gateway makes the embedding requests.** Root
reads the files and writes the index file. The vectors come from the gateway,
which holds the key they are paid with, so root never does.

**A build runs on a thread of its own.** A client's requests are answered one
at a time, and a build with an embedding model lasts as long as its requests to
the provider do. So ``build_source_index`` answers once the build has started,
and ``list_sources`` says of each folder whether a build is running or has
failed. A client asks again until it is over.

**Whether a folder is indexed is the task's to say**, in its ``sources``, which
the editor saves with the workflow. Root reports what is on disk: the folders,
and for each the index that was last built for it and whether its files have
changed since.
"""

from __future__ import annotations

import secrets
import threading
from pathlib import Path
from typing import Dict, List, Optional, Tuple
from urllib.parse import urlsplit

from ..graph import confined
from ..graph.spec import valid_node_name
from ..home import project_root
from ..index.chunk import INDEXED_SUFFIXES, is_indexed
from ..index.embed import EmbeddingModel, embedding_model
from ..index.store import MAX_FILE_BYTES, BuildGuard, build_index, index_path, index_root, index_status
from ..runtime.errors import EigenError, SourceIndexError, error_code
from ..supervisor.models import KnownEmbeddingModel, cost_band, read_known_embedding_models
from ..supervisor.runner import mint_session_token
from ..supervisor.workspace import node_source_dir, read_graph, remove_node

METHODS = frozenset({
    "list_sources",
    "read_source_file",
    "add_source_file",
    "delete_source",
    "build_source_index",
    "remove_source_index",
})

# The builds that are running, and the last one of each index that failed, by
# the index file. ``{"state": "building"}``, or ``{"state": "failed"}`` with the
# error and its code. An index with no entry is not being built.
#
# Module-level because root builds a new ``Root`` when its channels change, and
# a build must outlast that.
_builds: Dict[Path, dict] = {}
_lock = threading.Lock()


def _embedding_models() -> List[Tuple[EmbeddingModel, KnownEmbeddingModel]]:
    """The embedding models the project's list offers that this build can ask, with each one's entry.

    An entry whose provider this build has no embedding endpoint for is left out.
    """
    found = []
    for entry in read_known_embedding_models():
        model = embedding_model(entry.model, entry.label)
        if model is not None:
            found.append((model, entry))
    return found


def embedding_model_choices(gateway, rid) -> List[dict]:
    """The embedding models an editor offers, each with whether its key is stored."""
    return [
        {"id": model.id, "label": model.label, "provider": entry.provider, "secret": model.secret,
         "secret_present": gateway.secret_present(rid, model.secret),
         **({"cost_band": cost_band(entry)} if cost_band(entry) else {}),
         **({"input_price": entry.input_price} if entry.input_price is not None else {}),
         **({"cost_note": entry.cost_note} if entry.cost_note else {})}
        for model, entry in _embedding_models()
    ]


def _building(index: Path) -> bool:
    with _lock:
        return _builds.get(index, {}).get("state") == "building"


# How deep below its source folder an uploaded file may sit, and how long one
# part of its path may be.
_MAX_PATH_PARTS = 16
_MAX_PART_CHARS = 128


def _plain_file_parts(parts) -> bool:
    return len(parts) <= _MAX_PATH_PARTS and all(
        part and not part.startswith(".") and part == part.strip() and len(part) <= _MAX_PART_CHARS
        and not any(char in part for char in (":", "\\", "\0"))
        for part in parts
    )


def _file_parts(path) -> List[str]:
    """The parts of a document's path below its source folder, checked.

    The path comes from a browser. Each part is a plain name: none is empty,
    ``.`` or ``..``, none starts with a dot or holds a separator, and the file
    is of a kind an index reads.
    """
    if not isinstance(path, str) or not path or "\\" in path or "\0" in path:
        raise SourceIndexError("a source file is named by its path below its folder", code="root.sources.file_path_missing")
    parts = path.split("/")
    if not _plain_file_parts(parts):
        raise SourceIndexError(f"{path!r} is not a path a source file can have", code="root.sources.file_path_invalid")
    if not is_indexed(parts[-1]):
        raise SourceIndexError(
            f"{path!r} is not a Markdown or text file. A source holds {', '.join(INDEXED_SUFFIXES)} files", code="root.sources.file_kind"
        )
    return parts


class SourcesAdmin:
    """Serves the source requests of a client attached to this root."""

    def __init__(self, gateway, proxy=None):
        self.gateway = gateway
        self.proxy = proxy

    def delete_node(self, params: dict, graph_path: str | None = None, *, code_locked: bool = False) -> dict:
        """Delete the task while its source indexes have no active writer."""
        if not isinstance(params, dict):
            raise SourceIndexError("a task deletion request must be an object", code="root.sources.delete_node_request_invalid")
        name = str(params.get("name") or "")
        folder = index_root() / name
        with _lock:
            indexes = [index for index in _builds if index.parent == folder]
            if any(_builds[index]["state"] == "building" for index in indexes):
                raise SourceIndexError(
                    f"an index for task '{name}' is being built. Wait for it to finish",
                    code="root.sources.task_build_in_progress",
                )
            result = remove_node(params, graph_path, code_locked=code_locked)
            for index in indexes:
                _builds.pop(index)
            return result

    def handle(self, method: str, params, rid) -> dict:
        if not isinstance(params, dict):
            raise SourceIndexError("a source request must be an object", code="root.sources.request_must_object")
        node = params.get("node")
        if not valid_node_name(node) or node not in read_graph().nodes:
            raise SourceIndexError(f"there is no saved task called {node!r}", code="root.sources.no_such_task")
        if method == "list_sources":
            return self._listing(node, rid)
        source = params.get("source")
        if not valid_node_name(source):
            raise SourceIndexError(
                f"{source!r} is not a source name. A name is lowercase letters, digits, '-' or '_', "
                "starting with a letter or digit, and at most 64 characters", code="root.sources.source_name_invalid"
            )
        if method == "add_source_file":
            return self._add_file(node, source, params.get("path"), params.get("text"))
        if method == "read_source_file":
            return self._read_file(node, source, params.get("path"))
        folder = node_source_dir(node) / source
        if not confined.is_dir(node_source_dir(node), folder):
            raise SourceIndexError(f"task {node} has no source called {source}", code="root.sources.no_such_source")
        if _building(index_path(node, source)):
            raise SourceIndexError(
                f"the index of {source} is being built. Wait for it to finish", code="root.sources.build_in_progress"
            )
        if method == "delete_source":
            try:
                confined.empty_dir(node_source_dir(node), folder)
                folder.rmdir()
                index_path(node, source).unlink(missing_ok=True)
            except OSError as e:
                raise SourceIndexError(f"could not delete the source {source}: {e}", code="root.sources.could_not_delete")
            with _lock:
                _builds.pop(index_path(node, source), None)
            return self._listing(node, rid)
        if method == "remove_source_index":
            try:
                index_path(node, source).unlink(missing_ok=True)
            except OSError as e:
                raise SourceIndexError(f"could not remove the index of {source}: {e}", code="root.sources.could_not_remove_index")
            with _lock:
                _builds.pop(index_path(node, source), None)
            return self._listing(node, rid)
        if method == "build_source_index":
            self._start_build(node, source, params.get("embedding") or "", rid)
            return self._listing(node, rid)
        raise SourceIndexError(f"unknown source request: {method}", code="root.sources.unknown_request")

    def _listing(self, node: str, rid) -> dict:
        """The task's source folders as they are on disk, and what an index may be built with."""
        base = node_source_dir(node)
        sources = []
        names = []
        if confined.is_dir(project_root(), base):
            try:
                names = sorted(
                    entry.name for entry in base.iterdir()
                    if valid_node_name(entry.name) and entry.is_dir() and not entry.is_symlink()
                )
            except OSError:
                pass
        for name in names:
            folder = base / name
            files = [(path.relative_to(folder), path.stat().st_size) for path in folder.rglob("*")
                     if path.is_file() and not path.is_symlink()]
            sources.append({
                "name": name,
                "files": len(files),
                "bytes": sum(size for _, size in files),
                "file_paths": sorted(path.as_posix() for path, size in files
                                     if size <= MAX_FILE_BYTES and is_indexed(path.name) and _plain_file_parts(path.parts)),
                "index": index_status(folder, index_path(node, name)),
                # A build that is running, or the last one if it failed.
                "build": self._build_state(index_path(node, name)),
            })
        return {
            "sources": sources,
            "embedding_models": embedding_model_choices(self.gateway, rid),
            "file_suffixes": list(INDEXED_SUFFIXES),
            "max_file_bytes": MAX_FILE_BYTES,
        }

    def _read_file(self, node: str, source: str, path) -> dict:
        parts = _file_parts(path)
        try:
            data = confined.read_bytes(project_root(), node_source_dir(node).joinpath(source, *parts), limit=MAX_FILE_BYTES)
        except OSError as e:
            raise SourceIndexError(f"could not open {path} in the source {source}: {e}",
                                   code="root.sources.could_not_read") from e
        return {"text": data.decode("utf-8", errors="replace")}

    def _add_file(self, node: str, source: str, path, text) -> dict:
        parts = _file_parts(path)
        if not isinstance(text, str):
            raise SourceIndexError("a source file is uploaded as text", code="root.sources.file_not_text")
        data = text.encode("utf-8")
        if len(data) > MAX_FILE_BYTES:
            raise SourceIndexError(
                f"{path} is {len(data)} bytes, more than the {MAX_FILE_BYTES} a source file may be", code="root.sources.file_too_large"
            )
        base = node_source_dir(node)
        try:
            confined.write_bytes(base, base.joinpath(source, *parts), data)
        except OSError as e:
            raise SourceIndexError(f"could not store {path} in the source {source}: {e}", code="root.sources.could_not_store")
        return {"source": source, "path": "/".join(parts), "bytes": len(data)}

    @staticmethod
    def _build_state(index: Path):
        with _lock:
            state = _builds.get(index)
            return dict(state) if state else None

    def _start_build(self, node: str, source: str, embedding, rid) -> None:
        """Start building the index of ``source`` and return. ``list_sources`` says how it went.

        What can be refused without building is refused here, so the client is
        told in the reply: a model the project's list does not offer, or a key
        that is not stored.
        """
        model = None
        if embedding:
            model = next((offered for offered, _ in _embedding_models() if offered.id == embedding), None)
            if model is None:
                raise SourceIndexError(
                    f"{embedding!r} is not an embedding model the project's known_models.yaml offers",
                    code="root.sources.unknown_embedding_model",
                )
            if not self.gateway.secret_present(rid, model.secret):
                raise SourceIndexError(
                    f"{model.label} needs {model.secret}, which is not stored. Add it in Manage secrets, "
                    "or build the index without vector search", code="root.sources.embedding_key_missing"
                )
        index = index_path(node, source)
        with _lock:
            # Checked and set under one lock, so two requests cannot both start one.
            if _builds.get(index, {}).get("state") == "building":
                raise SourceIndexError(
                    f"the index of {source} is being built. Wait for it to finish", code="root.sources.build_in_progress"
                )
            _builds[index] = {"state": "building"}
        threading.Thread(
            target=self._run_build, args=(node_source_dir(node) / source, index, model, rid),
            name="index-build", daemon=True,
        ).start()

    def _run_build(self, folder: Path, index: Path, model, rid) -> None:
        """Build one index, on its own thread, and record how it ended.

        No request is waiting on this thread, so a failure is kept for
        ``list_sources`` to report. An error that is not one of ours is not
        caught: it ends the thread and is printed with its traceback. The
        record is still written on the way out, so the index is listed as
        failed and not as being built for ever.
        """
        outcome = {
            "state": "failed", "code": "root.sources.build_unexpected",
            "error": "the build stopped on an error it could not name. The server's own output has it",
        }
        try:
            self._build(folder, index, model, rid)
            outcome = None
        except EigenError as e:
            outcome = {"state": "failed", "error": str(e), "code": error_code(e)}
        finally:
            with _lock:
                if outcome is None:
                    _builds.pop(index, None)
                else:
                    _builds[index] = outcome

    def _build(self, folder: Path, index: Path, model, rid) -> None:
        build_embedded_index(self.gateway, self.proxy, folder, index, model, rid)


def build_embedded_index(gateway, proxy, folder: Path, index: Path, model: Optional[EmbeddingModel], rid,
                         *, guard: Optional[BuildGuard] = None) -> dict:
    """Build the index of ``folder`` at ``index``, with vectors from ``model`` when one is given.

    The gateway asks for the vectors, because the request spends the admin's
    key. Returns what :func:`build_index` returns.
    """
    if model is None:
        return build_index(folder, index, guard=guard)
    session_id = "index-build/" + secrets.token_hex(8)
    proxy_url = ""
    if proxy is not None:
        token = mint_session_token()
        # The build belongs to no task, so it has a proxy identity of its
        # own, allowed the one host the embedding model is at.
        proxy.register_session(session_id, token, allowlist=[urlsplit(model.url).hostname or ""])
        proxy_url = proxy.gateway_proxy_url(session_id, token)
    try:
        with gateway.embedder(model.id, rid, proxy=proxy_url) as embed:
            return build_index(folder, index, model.id, embed, guard=guard)
    finally:
        if proxy is not None:
            proxy.end_session(session_id)
