"""The model ids a client may offer: the curated ones, and the ones this ran.

Two lists, and they are different kinds of thing.

The **curated** list is what this build knows a hosted provider serves. It is
here rather than in the client because it is knowledge about the providers the
runtime routes to, and every client that connects should offer the same one —
a browser tab, and whatever speaks these verbs next.

The **noticed** list is what this install has actually been asked to run, kept
in ``<project>/system/last_models.json`` beside the supervisor's settings and
deliberately not in them: a setting is something the user chose and the install
obeys, while this is something the install noticed. Nobody edits it, nothing
reads it to decide anything, and losing it costs a user one retyped id. It
exists because the ids that matter most on a machine running its own server are
exactly the ones nothing can be built knowing — so the supervisor remembers what
it has run and hands the list back to whichever client connects next. That is
also why it is kept here rather than in the browser: the ids belong to the
machine the models run on, not to the tab that named one.

Local models are in neither. What a machine serves is whatever was pulled or
loaded there, which is thousands of names and no list worth curating; what a
client is offered instead is the engine names, and it builds
``<engine>/<model>`` from one of those and a name the user types.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import List, Optional

from ..runtime.context_manager import history_chars_for
from ..runtime.providers import LOCAL_ENGINES, THINKING_CAPABILITIES
from .memory import system_dir

MODELS_FILE = "last_models.json"

# The hosted model ids this build knows, in the order a picker shows them:
# grouped by the provider that serves them, newest family first within a
# provider. A picker is a convenience and never a constraint — the runtime
# routes whatever id it is given, and a client can always send one that is not
# here — so an id going stale costs a user one typed name rather than a failed
# run.
KNOWN_MODELS = (
    ("OpenAI", "gpt-5.6-luna", 1_050_000, 128_000, 8_192),
    ("OpenAI", "gpt-5.6-terra", 1_050_000, 128_000, 8_192),
    ("OpenAI", "gpt-5.6-sol", 1_050_000, 128_000, 8_192),
    ("Anthropic", "claude-fable-5-1", 1_000_000, 128_000, 8_192),
    ("Anthropic", "claude-opus-5-5", 1_000_000, 128_000, 8_192),
    ("Anthropic", "claude-sonnet-5-5", 1_000_000, 128_000, 8_192),
    ("Anthropic", "claude-haiku-4-5-20251001", 200_000, 64_000, 8_192),
)

# How many ids are kept. A picker is a convenience, and a list longer than this
# is one the user scrolls rather than reads.
LIMIT = 20


def known_history_chars(model: str, response_tokens: int) -> Optional[int]:
    """The history budget for a model this build knows, or ``None`` for any other."""
    for _provider, known, context_window, _max_out, _default_out in KNOWN_MODELS:
        if known == model:
            return history_chars_for(context_window, response_tokens)
    return None


def models_path() -> Path:
    return system_dir() / MODELS_FILE


def known_models() -> dict:
    """The ids this build knows, and the engine names a local one is built from.

    Both halves of what a picker offers besides what the install has run. The
    models carry the provider that serves them, because that is what the choice
    turns on — an account and a key — and it is what a client groups by.

    Answered from constants, so it needs no session, no keychain and no
    provider: it is what this build knows, not what any account can reach.
    """
    return {
        "models": [
            {
                "provider": provider,
                "model": model,
                "context_window": {"value": context_window, "editable": False},
                "max_output_tokens": {"value": max_output_tokens, "editable": False},
                "default_output_tokens": {"value": default_output_tokens, "editable": True},
                **({"thinking": THINKING_CAPABILITIES[model].to_wire()}
                   if model in THINKING_CAPABILITIES else {}),
                # Characters of history kept before compaction, worked out from
                # the context window. What a task is set to when this model is
                # picked, and the user's to change.
                "history_chars": {
                    "value": history_chars_for(context_window, default_output_tokens),
                    "editable": True,
                },
            }
            for provider, model, context_window, max_output_tokens, default_output_tokens in KNOWN_MODELS
        ],
        "engines": list(LOCAL_ENGINES),
    }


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
