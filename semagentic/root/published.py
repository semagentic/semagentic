"""What tasks publish, and how a new version replaces the last.

A task granted ``PublishFiles`` publishes files that the tasks using them
read, in every conversation. Root does all of the publishing. No supervisor
does, because a supervisor works for one conversation or one scheduled run,
and what is published serves all of them.

**Two folders per task.** ``published/<task>/`` holds the versions readers see,
in the project's state folder. ``publishing/<task>/`` is where the task's ``PublishFiles``
puts each file, in the folder of the conversation or scheduled run it is working in, so that
two conversations running the same task each have their own. The two are kept
apart so that a reader never sees a file half-written.

**What one pass publishes, it publishes whole or not at all.** A pass is the
work one message starts: a conversation's message, or a scheduled run.
:func:`stage` gives each publishing task a folder that starts as a copy of
the current version. When a pass succeeds, :func:`publish` copies each folder
that differs from the current version into the next version. When it fails,
:func:`refresh` puts each folder back to the current version. A folder that
matches the current version publishes nothing, so a pass that changed nothing
does not count as publishing.

**A version goes out by switching a link.** A reader's sandbox mounts the whole
``published/<task>/`` folder. A version is a folder in it, named by the time it
was published, and ``current`` is a relative link to the newest one. Replacing
the link with ``os.replace`` is atomic, and a sandbox that is already running
sees the new version through the same mount. Replacing the mounted folder
itself would not work: the mount would keep showing the folder it was made
with. The version before the newest one is kept as well, for a reader still
partway through reading it.

**The publishing folder stays where it is.** A conversation's sandboxes keep
running between passes, with that folder mounted, so it is copied from and
refilled in place, never moved or replaced.

**Many conversations, one version at a time.** Two conversations that publish
the same task one after the other each publish a whole version, and the later
one replaces the earlier. :func:`refresh` before each pass starts a
conversation from the latest version, so what it publishes builds on the
latest version it could have seen. Publishing and refreshing take one lock,
so a version is never copied while another goes out.

Root never follows a link the task left in what it wrote. Copies keep links as
links, and removal does not follow links.

Publishing and refreshing must happen only while no sandbox of that
conversation is working, between passes or after its sandboxes have stopped.
Otherwise a sandbox could still be writing in the folder being copied.
"""

from __future__ import annotations

import filecmp
import os
import shutil
import threading
from datetime import datetime
from pathlib import Path
from typing import FrozenSet, Iterable, Optional

from ..graph.layout import PUBLISHED_CURRENT, published_version_name
from ..supervisor.workspace import published_dir, publishing_dir

# How many versions a task's published folder keeps: the current one, and the
# one before it for a reader that started reading it before the switch.
_KEPT_VERSIONS = 2

# The end of the name a version is copied under before it is renamed into
# place, so a reader listing the folder never takes a half-copied version.
_COPYING = ".copying"

# Held while a version is copied out or a publishing folder refilled, so one
# conversation's publish never interleaves with another's.
_lock = threading.Lock()


def stage(tasks: Iterable[str], root: Path) -> None:
    """Give each of ``tasks`` a folder to publish in, in the folder ``root``, holding a copy of its current version.

    Whatever was in the folder is dropped first. Raises ``OSError`` when a
    folder cannot be made.
    """
    with _lock:
        for task in sorted(tasks):
            target = publishing_dir(task, root)
            _remove(target)
            target.parent.mkdir(parents=True, exist_ok=True)
            current = _current(task)
            if current is None:
                target.mkdir()
            else:
                shutil.copytree(current, target, symlinks=True)


def publish(tasks: Iterable[str], root: Path, now: datetime) -> FrozenSet[str]:
    """Make what each of ``tasks`` wrote in ``root`` the version its readers see, as of ``now``.

    Returns the tasks that published a new version. A task whose folder is
    missing, or matches its current version, publishes nothing. Raises
    ``OSError`` when a version cannot be put in place. A task whose version
    did go out before the failure keeps it.
    """
    changed = set()
    with _lock:
        for task in sorted(tasks):
            source = publishing_dir(task, root)
            if not source.is_dir() or source.is_symlink():
                continue
            if _same_tree(_current(task), source):
                continue
            folder = published_dir(task)
            folder.mkdir(parents=True, exist_ok=True)
            name = _free_name(folder, published_version_name(now))
            copying = folder / f".{name}{_COPYING}"
            _remove(copying)
            shutil.copytree(source, copying, symlinks=True)
            os.rename(copying, folder / name)
            link = folder / f".{name}.{PUBLISHED_CURRENT}"
            os.symlink(name, link)
            os.replace(link, folder / PUBLISHED_CURRENT)
            _prune(folder, name)
            changed.add(task)
    return frozenset(changed)


def refresh(tasks: Iterable[str], root: Path) -> None:
    """Make each of ``tasks``'s folder in ``root`` hold its current version again, in place.

    For a conversation about to start a pass, which may have fallen behind
    another conversation's publish, and for one whose pass failed. A folder
    that already matches is left alone. Raises ``OSError`` when a folder
    cannot be refilled.
    """
    with _lock:
        for task in sorted(tasks):
            target = publishing_dir(task, root)
            if not target.is_dir() or target.is_symlink():
                continue
            current = _current(task)
            if _same_tree(current, target):
                continue
            for entry in list(target.iterdir()):
                _remove(entry)
            if current is not None:
                shutil.copytree(current, target, symlinks=True, dirs_exist_ok=True)


def discard(tasks: Iterable[str], root: Path) -> None:
    """Drop each of ``tasks``'s folder in ``root``, for a scheduled run that is over."""
    for task in tasks:
        _remove(publishing_dir(task, root))


def _current(task: str) -> Optional[Path]:
    """The folder of ``task``'s current version, or ``None`` before it first publishes.

    Only a version folder directly inside the task's published folder counts,
    so a link that points anywhere else is treated as no version at all.
    """
    folder = published_dir(task)
    try:
        name = os.readlink(folder / PUBLISHED_CURRENT)
    except OSError:
        return None
    version = folder / name
    if os.sep in name or name.startswith(".") or version.is_symlink() or not version.is_dir():
        return None
    return version


def _same_tree(version: Optional[Path], folder: Path) -> bool:
    """Whether ``folder`` holds exactly what ``version`` does. No version matches an empty folder.

    Names, kinds, file contents and link targets are compared. No link is
    followed.
    """
    if version is None:
        try:
            return not any(folder.iterdir())
        except OSError:
            return False
    try:
        left = {entry.name: entry for entry in os.scandir(version)}
        right = {entry.name: entry for entry in os.scandir(folder)}
    except OSError:
        return False
    if left.keys() != right.keys():
        return False
    for name, one in left.items():
        other = right[name]
        if one.is_symlink() or other.is_symlink():
            if not (one.is_symlink() and other.is_symlink()) or os.readlink(one.path) != os.readlink(other.path):
                return False
        elif one.is_dir(follow_symlinks=False):
            if not other.is_dir(follow_symlinks=False) or not _same_tree(Path(one.path), Path(other.path)):
                return False
        elif one.is_file(follow_symlinks=False):
            if not other.is_file(follow_symlinks=False) or not filecmp.cmp(one.path, other.path, shallow=False):
                return False
        else:
            return False
    return True


def _free_name(folder: Path, name: str) -> str:
    """``name``, or ``name`` with a suffix when a version by that name is already there."""
    candidate, count = name, 1
    while os.path.lexists(folder / candidate):
        count += 1
        candidate = f"{name}-{count}"
    return candidate


def _prune(folder: Path, newest: str) -> None:
    """Remove every version in ``folder`` but the newest few, and anything a failed publish left."""
    versions = sorted(
        (entry for entry in folder.iterdir() if entry.name != PUBLISHED_CURRENT and not entry.name.startswith(".")),
        key=lambda entry: entry.name,
    )
    keep = {newest, *(entry.name for entry in versions[-_KEPT_VERSIONS:])}
    for entry in versions:
        if entry.name not in keep:
            _remove(entry)
    for entry in folder.iterdir():
        if entry.name.startswith(".") and entry.name.endswith((f".{PUBLISHED_CURRENT}", _COPYING)):
            _remove(entry)


def _remove(path: Path) -> None:
    """Delete ``path`` whatever it is, without following a link."""
    if path.is_symlink() or path.is_file():
        path.unlink(missing_ok=True)
    elif path.is_dir():
        shutil.rmtree(path, ignore_errors=True)
