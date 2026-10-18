"""File access below a root, refusing every symlink and special file under it.

The supervisor is not sandboxed. It reads and writes inside each node's mount
on the host — the spec copy, the inbox, the outbox — and the node can rewrite
anything in its own mount, `Bash` included. A symlink the node leaves there is
resolved on the host by whoever follows it. Followed by the supervisor, a link
in an outbox would read any file the user can read and carry it along an edge
or out to the chat; a link where the supervisor writes would overwrite any file
the user can write.

So every path handed to this module is opened one component at a time from a
``root`` the caller trusts, with ``O_NOFOLLOW`` on each, and a file is read only
if it is a regular file. A FIFO would block the reader forever, and a symlink
is refused rather than followed whether it names something inside the root or
not. A write lands on a fresh temporary name opened with ``O_EXCL`` and is then
renamed into place; a rename replaces a link at the destination rather than
writing through it.

Each component is opened relative to the directory descriptor of the one
before, so a node swapping a directory for a link between two steps changes
nothing that has already been opened. Where the platform has no ``dir_fd``
support (Windows), each component is checked with ``lstat`` instead, which
refuses the same links but leaves the window between the check and the use.

The root itself is trusted: it is a folder the supervisor created outside the
mount, or the mount point, which the node can empty but cannot replace.
"""

from __future__ import annotations

import os
import shutil
import stat
import uuid
from pathlib import Path
from typing import List, Optional, Sequence

_FD_WALK = (
    hasattr(os, "O_NOFOLLOW")
    and hasattr(os, "O_DIRECTORY")
    and os.open in os.supports_dir_fd
    and os.stat in os.supports_dir_fd
    and os.scandir in os.supports_fd
)
_NOFOLLOW = getattr(os, "O_NOFOLLOW", 0)
_DIRECTORY = getattr(os, "O_DIRECTORY", 0)
_NONBLOCK = getattr(os, "O_NONBLOCK", 0)
_BINARY = getattr(os, "O_BINARY", 0)


def _parts(root: Path, path: Path) -> List[str]:
    """``path``'s components below ``root``. Raises if it is not below it."""
    try:
        parts = Path(path).relative_to(root).parts
    except ValueError:
        raise OSError(f"{path} is not under {root}")
    if any(part in ("", ".", "..") for part in parts):
        raise OSError(f"{path} is not a plain path under {root}")
    return list(parts)


def _refuse_link(path: Path) -> None:
    if os.path.islink(path):
        raise OSError(f"{path} is a symlink, which is not followed")


# -- directories ------------------------------------------------------------

def _open_dir(root: Path, parts: Sequence[str], create: bool) -> int:
    """A descriptor for the directory ``root/parts``, never through a link."""
    fd = os.open(root, os.O_RDONLY | _DIRECTORY)
    for part in parts:
        try:
            if create:
                try:
                    os.mkdir(part, dir_fd=fd)
                except FileExistsError:
                    pass
            # A link here fails with ELOOP or ENOTDIR rather than being followed.
            child = os.open(part, os.O_RDONLY | _DIRECTORY | _NOFOLLOW, dir_fd=fd)
        finally:
            os.close(fd)
        fd = child
    return fd


def _checked_dir(root: Path, parts: Sequence[str], create: bool) -> Path:
    """The path-based equivalent of :func:`_open_dir`, for platforms without ``dir_fd``."""
    path = Path(root)
    for part in parts:
        path = path / part
        _refuse_link(path)
        if create:
            path.mkdir(exist_ok=True)
        if not path.is_dir():
            raise NotADirectoryError(f"{path} is not a directory")
    return path


def make_dirs(root: Path, directory: Path) -> None:
    """Create ``directory`` and any missing parent below ``root``."""
    parts = _parts(root, directory)
    if _FD_WALK:
        os.close(_open_dir(root, parts, create=True))
    else:
        _checked_dir(root, parts, create=True)


def is_dir(root: Path, directory: Path) -> bool:
    """Whether ``directory`` is a directory reached without a link."""
    try:
        parts = _parts(root, directory)
        if _FD_WALK:
            os.close(_open_dir(root, parts, create=False))
        else:
            _checked_dir(root, parts, create=False)
    except OSError:
        return False
    return True


def regular_files(root: Path, directory: Path) -> List[str]:
    """The names of the regular files in ``directory``, sorted. Links are left out.

    A directory that is missing, or is reached through a link, has none.
    """
    try:
        parts = _parts(root, directory)
        if _FD_WALK:
            fd = _open_dir(root, parts, create=False)
            try:
                with os.scandir(fd) as entries:
                    return sorted(e.name for e in entries if e.is_file(follow_symlinks=False))
            finally:
                os.close(fd)
        path = _checked_dir(root, parts, create=False)
        return sorted(p.name for p in path.iterdir() if p.is_file() and not p.is_symlink())
    except OSError:
        return []


def _remove_tree(parent_fd: int, name: str) -> None:
    fd = os.open(name, os.O_RDONLY | _DIRECTORY | _NOFOLLOW, dir_fd=parent_fd)
    try:
        with os.scandir(fd) as entries:
            for entry in list(entries):
                if entry.is_dir(follow_symlinks=False):
                    _remove_tree(fd, entry.name)
                else:
                    os.unlink(entry.name, dir_fd=fd)
    finally:
        os.close(fd)
    os.rmdir(name, dir_fd=parent_fd)


def empty_dir(root: Path, directory: Path) -> None:
    """Make ``directory`` an empty directory, whatever was there.

    A link in its place is removed, not followed, and so is any link inside it.
    """
    parts = _parts(root, directory)
    if not parts:
        raise OSError(f"refusing to empty the root {root}")
    if not _FD_WALK:
        path = _checked_dir(root, parts[:-1], create=True) / parts[-1]
        if path.is_symlink() or path.is_file():
            path.unlink()
        elif path.is_dir():
            shutil.rmtree(path)
        path.mkdir()
        return
    parent = _open_dir(root, parts[:-1], create=True)
    try:
        name = parts[-1]
        try:
            mode = os.stat(name, dir_fd=parent, follow_symlinks=False).st_mode
        except FileNotFoundError:
            mode = None
        if mode is not None:
            if stat.S_ISDIR(mode):
                _remove_tree(parent, name)
            else:
                os.unlink(name, dir_fd=parent)
        os.mkdir(name, dir_fd=parent)
    finally:
        os.close(parent)


# -- files ------------------------------------------------------------------

def read_bytes(root: Path, path: Path, limit: Optional[int] = None) -> bytes:
    """The bytes of the regular file at ``path``.

    Raises ``OSError`` for a link, a directory, a FIFO or a device, and for a
    file longer than ``limit`` bytes when one is given.
    """
    parts = _parts(root, path)
    if not parts:
        raise IsADirectoryError(f"{path} is a directory")
    if _FD_WALK:
        parent = _open_dir(root, parts[:-1], create=False)
        try:
            # Non-blocking, so opening a FIFO returns instead of waiting for a writer.
            fd = os.open(parts[-1], os.O_RDONLY | _NOFOLLOW | _NONBLOCK, dir_fd=parent)
        finally:
            os.close(parent)
    else:
        target = _checked_dir(root, parts[:-1], create=False) / parts[-1]
        _refuse_link(target)
        fd = os.open(target, os.O_RDONLY | _BINARY)
    with os.fdopen(fd, "rb") as handle:
        info = os.fstat(handle.fileno())
        if not stat.S_ISREG(info.st_mode):
            raise OSError(f"{path} is not a regular file")
        if limit is not None and info.st_size > limit:
            raise OSError(f"{path} is {info.st_size} bytes, more than the {limit} allowed")
        data = handle.read() if limit is None else handle.read(limit + 1)
    if limit is not None and len(data) > limit:
        raise OSError(f"{path} is more than the {limit} bytes allowed")
    return data


def read_text(root: Path, path: Path) -> str:
    return read_bytes(root, path).decode("utf-8", errors="replace")


def write_bytes(root: Path, path: Path, data: bytes) -> None:
    """Write ``data`` to ``path`` whole or not at all, creating its directory.

    The bytes land on a temporary name no other file has, opened with
    ``O_EXCL``, and are renamed over ``path``. A link already at ``path`` is
    replaced by the file rather than written through.
    """
    parts = _parts(root, path)
    if not parts:
        raise IsADirectoryError(f"{path} is a directory")
    name = parts[-1]
    tmp = f".{name}.{uuid.uuid4().hex}.tmp"
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | _NOFOLLOW | _BINARY
    if _FD_WALK:
        parent = _open_dir(root, parts[:-1], create=True)
        try:
            fd = os.open(tmp, flags, 0o666, dir_fd=parent)
            replaced = False
            try:
                with os.fdopen(fd, "wb") as handle:
                    handle.write(data)
                    handle.flush()
                    os.fsync(handle.fileno())
                os.replace(tmp, name, src_dir_fd=parent, dst_dir_fd=parent)
                replaced = True
            finally:
                if not replaced:
                    try:
                        os.unlink(tmp, dir_fd=parent)
                    except OSError:
                        pass
        finally:
            os.close(parent)
        return
    directory = _checked_dir(root, parts[:-1], create=True)
    fd = os.open(directory / tmp, flags, 0o666)
    replaced = False
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(directory / tmp, directory / name)
        replaced = True
    finally:
        if not replaced:
            (directory / tmp).unlink(missing_ok=True)


def write_text(root: Path, path: Path, text: str) -> None:
    write_bytes(root, path, text.encode("utf-8"))
