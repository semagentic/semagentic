"""The model ids this install has run, and the file they are kept in.

``~/.semagentic/memory/models.json``, beside the supervisor's settings and
deliberately not in them: a setting is something the user chose and the install
obeys, while this is something the install *noticed*. Nobody edits it, nothing
reads it to decide anything, and losing it costs a user one retyped id.

It exists because a model id is typed, not picked. A client offers the ids it
was built knowing about, and the ones that matter most on a machine running its
own server are exactly the ones it cannot know — so the supervisor remembers
what it has been asked to run and hands the list back to whichever client
connects next. That is also why it is kept here rather than in the browser: the
ids belong to the machine the models run on, not to the tab that named one.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import List

from .memory import memory_dir

MODELS_FILE = "models.json"

# How many ids are kept. A picker is a convenience, and a list longer than this
# is one the user scrolls rather than reads.
LIMIT = 20


def models_path() -> Path:
    return memory_dir() / MODELS_FILE


def recent_models() -> dict:
    """The ids this install has run, most recently used first.

    Missing or unreadable is an empty list rather than an error. This is a
    convenience a client shows in a picker: a client that cannot be told what
    was used before is a client that offers less, not one that cannot connect.
    """
    return {"models": _read()}


def remember_model(model: str) -> None:
    """Record that a session ran with ``model``, putting it at the front.

    Most recent first, deduplicated, because the list is read in the order it is
    shown. Called where the config for a run is resolved, so what is recorded is
    the id the session actually ran with rather than one a client asked for and
    a file overrode.
    """
    model = str(model or "").strip()
    if not model:
        return
    _write([model] + [known for known in _read() if known != model])


def _write(ids: List[str]) -> None:
    """Put the list on disk. A write that fails is dropped.

    Nothing about a run depends on this file, and a full disk is not a reason to
    refuse to start an agent — or to fail the click that removed an id.
    """
    try:
        path = models_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps({"models": ids[:LIMIT]}, indent=2) + "\n", encoding="utf-8")
    except OSError:
        pass


def forget_model(model: str) -> dict:
    """Drop one id from the list, and answer with what is left.

    The list is what the supervisor noticed, so it fills with ids nobody meant
    to keep — a typo, a model that was tried once. Removing one is the only
    thing a client may do to this file: it cannot add, because what belongs here
    is what actually ran.

    Answering with the list means a client that removed one has the new list
    without asking for it again, and two clients cannot disagree about what is
    left.
    """
    model = str(model or "").strip()
    ids = [known for known in _read() if known != model]
    _write(ids)
    return {"models": ids}


def _read() -> List[str]:
    try:
        data = json.loads(models_path().read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return []
    ids = data.get("models") if isinstance(data, dict) else None
    if not isinstance(ids, list):
        return []
    return [str(one) for one in ids if isinstance(one, str) and one.strip()][:LIMIT]
