"""The model ids a client may offer: the curated ones, and the ones this ran.

Two lists, and they are different kinds of thing.

The **curated** list is the hosted models a hosted provider serves, kept in
``<project>/system/known_models.yaml``. A project starts with the list this
build ships, and the file is the project's to edit from then on: a new model
is a new entry, with no code change. It is the supervisor's rather than the
client's because it is knowledge about the providers the runtime routes to,
and every client that connects should offer the same one — a browser tab, and
whatever speaks these verbs next.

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

import ipaddress
import json
import secrets
import shutil
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path
from types import SimpleNamespace
from typing import List, Optional
from urllib.parse import urlsplit

import yaml

from ..home import project_root
from ..runtime.context_manager import history_chars_for
from ..runtime.errors import EigenError
from ..runtime.live_providers import live_prefixes, live_provider_class
from ..runtime.providers import LOCAL_ENGINES, ProviderKind, ThinkingCapabilities, build_provider, kind_from_model, strip_prefix
from ..runtime.providers.ollama import context_length_from_show, thinking_from_show
from ..runtime.providers.openai import max_context_from_models
from ..system_settings import SYSTEM_DIR
from .settings import system_dir

MODELS_FILE = "last_models.json"

KNOWN_MODELS_FILE = "known_models.yaml"

# The list a new project starts with, shipped at the top of the package.
_SEED_FILE = Path(__file__).resolve().parent.parent / KNOWN_MODELS_FILE


@dataclass(frozen=True)
class KnownModel:
    """One entry of ``known_models.yaml``: a hosted model id and its limits, in tokens."""

    provider: str
    model: str
    context_window: int
    max_output_tokens: int
    default_output_tokens: int
    # The name people see and may type. The id itself for an entry that names none.
    label: str = ""
    # US dollars per million cached input tokens, or None for a model with no such rate.
    cached_input_price: Optional[float] = None
    # The cost band set by hand, for a model with no cached input price.
    cost_band: Optional[int] = None
    # The price in words, for a model with no cached input price.
    cost_note: str = ""
    capabilities: dict = field(default_factory=dict)


@dataclass(frozen=True)
class KnownEmbeddingModel:
    """One entry of ``known_models.yaml`` marked ``kind: embedding``: a model an index can be built with."""

    provider: str
    model: str
    # The name the Documents tab shows. The id itself for an entry that names none.
    label: str
    # US dollars per million input tokens, or None for a model priced by hand.
    input_price: Optional[float] = None
    # The cost band set by hand, for a model with no input price.
    cost_band: Optional[int] = None
    # The price in words, for a model with no input price.
    cost_note: str = ""


# Where the cost bands meet, in US dollars per million cached input tokens.
CHEAP_BELOW = 0.05
MODERATE_BELOW = 0.20

# How many ids are kept. A picker is a convenience, and a list longer than this
# is one the user scrolls rather than reads.
LIMIT = 20


def known_history_chars(model: str, response_tokens: int) -> Optional[int]:
    """The history budget for a model the project's list names, or ``None`` for any other."""
    for entry in read_known_models():
        if entry.model == model:
            return history_chars_for(entry.context_window, response_tokens)
    return None


def known_model_id(name: str) -> str:
    """The id ``name`` stands for: its own, if the list gives it a label.

    An id in the list wins over a label, and a name the list does not hold is
    returned as it is, so an id typed by hand still reaches the runtime.
    """
    entry = resolve_known_model(name)
    return entry.model if entry else name


def resolve_known_model(name: str) -> Optional[KnownModel]:
    entries = read_known_models()
    return (next((entry for entry in entries if entry.model == name), None)
            or next((entry for entry in entries if entry.label == name), None))


def unlisted_model_capabilities(model: str) -> dict:
    """Capabilities for a typed id, including entries hidden from the picker."""
    for data in _known_entries():
        if isinstance(data, dict) and data.get("kind") == "unlisted" and data.get("model") == model:
            return _model_capabilities(data, model)
    return _seed_capabilities().get(model, {}).copy()


def models_path() -> Path:
    return system_dir() / MODELS_FILE


def known_models_path() -> Path:
    return system_dir() / KNOWN_MODELS_FILE


def seed_known_models(root: Path) -> None:
    """Write the list this build ships into the project at ``root``, replacing what is there."""
    path = Path(root) / SYSTEM_DIR / KNOWN_MODELS_FILE
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(_SEED_FILE, path)
    except OSError as e:
        raise EigenError(f"could not write the known models list at {path}: {e}", code="supervisor.models.could_not_write_known")


def read_known_models() -> List[KnownModel]:
    """The project's curated models a task can run on, in the order the file lists them.

    Read on every call, so an edit to the file reaches the next client that
    asks and the next session that starts, without a restart. A project that has no file yet is given this build's list first.
    An unreadable or malformed file is an empty list, and an entry missing a
    field is skipped: the picker offers less, and every id can still be typed.
    An entry with a ``kind`` is not one of these.
    """
    return [entry for entry in map(_known_model, _known_entries()) if entry is not None]


def read_known_embedding_models() -> List[KnownEmbeddingModel]:
    """The project's curated embedding models, the entries marked ``kind: embedding``, in file order."""
    return [entry for entry in map(_known_embedding_model, _known_entries()) if entry is not None]


def _known_entries() -> list:
    """The entries of the project's file as written, or ``[]`` when it cannot be read."""
    path = known_models_path()
    if not path.exists():
        try:
            seed_known_models(project_root())
        except EigenError:
            return []
    return _entries_from(path)


def _entries_from(path: Path) -> list:
    try:
        data = yaml.safe_load(path.read_text(encoding="utf-8"))
    except (OSError, yaml.YAMLError):
        return []
    entries = data.get("models") if isinstance(data, dict) else None
    return entries if isinstance(entries, list) else []


@lru_cache(maxsize=1)
def _seed_capabilities() -> dict:
    return {
        data["model"]: _model_capabilities(data)
        for data in _entries_from(_SEED_FILE)
        if _named(data) is not None and data.get("kind") != "embedding"
    }


def _model_capabilities(data: dict, model: Optional[str] = None) -> dict:
    # An older project file can omit the capability fields for shipped model ids.
    capabilities = _seed_capabilities().get(model, {}).copy() if model is not None else {}
    if "thinking" in data:
        thinking = ThinkingCapabilities.from_wire(data["thinking"])
        if thinking is None:
            capabilities.pop("thinking", None)
        else:
            capabilities["thinking"] = thinking.to_wire()
    if "supports_temperature" in data:
        temperature = data["supports_temperature"]
        if isinstance(temperature, bool):
            capabilities["supports_temperature"] = temperature
        else:
            capabilities.pop("supports_temperature", None)
    return capabilities


def _named(data):
    """An entry's provider and model id, stripped, or None when it lacks either."""
    if not isinstance(data, dict):
        return None
    provider, model = data.get("provider"), data.get("model")
    if not (isinstance(provider, str) and provider.strip() and isinstance(model, str) and model.strip()):
        return None
    return provider.strip(), model.strip()


def _pricing(data, price_field: str):
    """An entry's price under ``price_field``, its hand-set band and its note, each None or "" when absent."""
    price = data.get(price_field)
    if not (isinstance(price, (int, float)) and not isinstance(price, bool) and price > 0):
        price = None
    band = data.get("cost_band")
    if band not in (1, 2, 3) or isinstance(band, bool):
        band = None
    note = data.get("cost_note")
    note = note.strip() if isinstance(note, str) else ""
    return price, band, note


def _label(data, model: str) -> str:
    label = data.get("label")
    return (label.strip() if isinstance(label, str) else "") or model


def _known_model(data) -> Optional[KnownModel]:
    named = _named(data)
    if named is None or "kind" in data:
        return None
    limits = [data.get(name) for name in ("context_window", "max_output_tokens", "default_output_tokens")]
    if not all(isinstance(n, int) and not isinstance(n, bool) and n > 0 for n in limits):
        return None
    return KnownModel(*named, *limits, _label(data, named[1]), *_pricing(data, "cached_input_price"),
                      _model_capabilities(data, named[1]))


def _known_embedding_model(data) -> Optional[KnownEmbeddingModel]:
    named = _named(data)
    if named is None or data.get("kind") != "embedding":
        return None
    return KnownEmbeddingModel(*named, _label(data, named[1]), *_pricing(data, "input_price"))


def cost_band(entry) -> Optional[int]:
    """An entry's cost band: 1 cheap, 2 moderate, 3 expensive, or None for no mark.

    A model a task runs on is banded by its cached input price, and an embedding
    model by its input price, over the same ranges. The ranges are the same for
    every provider, so a mark can be compared across them. An entry with no
    price has the band its file sets.
    """
    price = entry.input_price if isinstance(entry, KnownEmbeddingModel) else entry.cached_input_price
    if price is None:
        return entry.cost_band
    if price < CHEAP_BELOW:
        return 1
    return 2 if price < MODERATE_BELOW else 3


# The provider whose first listed model a new task starts on. The list is sorted
# cheapest first within each provider, so this is that provider's cheapest model.
NEW_TASK_PROVIDER = ProviderKind.OPENAI


def new_task_model(entries: List[KnownModel]) -> Optional[str]:
    """The model a new task starts on: the first entry served by ``NEW_TASK_PROVIDER``.

    A voice model is skipped, because a task on one works only on calls. None
    when the list has no such entry, which leaves the editor on its own default.
    """
    for entry in entries:
        if entry.provider.lower() == NEW_TASK_PROVIDER.value and live_provider_class(entry.model) is None:
            return entry.model
    return None


def known_models() -> dict:
    """The project's curated ids, and the engine names a local one is built from.

    Both halves of what a picker offers besides what the install has run. The
    models carry the provider that serves them, because that is what the choice
    turns on — an account and a key — and it is what a client groups by.

    Answered from the project's file, so it needs no session, no keychain and
    no provider: it is what the list says a provider serves, not what any
    account can reach.
    """
    entries = read_known_models()
    return {
        "voice_model_prefixes": live_prefixes(),
        "new_task_model": new_task_model(entries),
        "models": [
            {
                "provider": entry.provider,
                "model": entry.model,
                "label": entry.label,
                "context_window": {"value": entry.context_window, "editable": False},
                "max_output_tokens": {"value": entry.max_output_tokens, "editable": False},
                "default_output_tokens": {"value": entry.default_output_tokens, "editable": True},
                **entry.capabilities,
                **({"cost_band": cost_band(entry)} if cost_band(entry) else {}),
                **({"cached_input_price": entry.cached_input_price}
                   if entry.cached_input_price is not None else {}),
                **({"cost_note": entry.cost_note} if entry.cost_note else {}),
                # Characters of history kept before compaction, worked out from
                # the context window. What a task is set to when this model is
                # picked, and the user's to change.
                "history_chars": {
                    "value": history_chars_for(entry.context_window, entry.default_output_tokens),
                    "editable": True,
                },
            }
            for entry in entries
        ],
        "engines": list(LOCAL_ENGINES),
    }


def local_model_info(gateway, proxy, model: str, base_url: str, max_tokens: int, rid) -> dict:
    """What the server of a model served on this machine says about it, for the editor.

    The editor's table holds only the hosted models the project's list names, so a
    local model's limits come from its server instead: the context window its
    ``/models`` reports, or for Ollama the context length ``/api/show`` gives,
    which is the size the runtime asks Ollama to run the model at. A reply may use
    whatever of that window the prompt leaves, so that is its output limit too.
    The history budget is the one the runtime works out from the same window when
    the task runs. ``None`` for each one the server does not report. Ollama also
    says which thinking control the model takes, given as ``thinking`` in the
    shape the curated entries use.
    """
    model = str(model or "").strip()
    engine = model.split("/", 1)[0] if "/" in model else ""
    if engine not in LOCAL_ENGINES:
        raise EigenError(f"{model!r} is not a model served on this machine", code="supervisor.models.not_model_served_machine")
    provider = build_provider(model, SimpleNamespace(base_url=str(base_url or "")))
    window, thinking = None, None
    if kind_from_model(model) is ProviderKind.OPENAI:
        window = max_context_from_models(_listing(gateway, proxy, provider.base_url + "/models", rid), model)
    elif kind_from_model(model) is ProviderKind.OLLAMA:
        details = _listing(gateway, proxy, provider.base_url + "/api/show", rid, body={"model": strip_prefix(model)})
        window = context_length_from_show(details)
        thinking = thinking_from_show(details)
    reply_tokens = max_tokens if isinstance(max_tokens, int) and max_tokens > 0 else 0
    return {
        "model": model,
        "context_window": window,
        "max_output_tokens": window,
        "history_chars": history_chars_for(window, reply_tokens) if window else None,
        **({"thinking": thinking.to_wire()} if thinking else {}),
    }


def _listing(gateway, proxy, url: str, rid, body: Optional[dict] = None) -> dict:
    """``url``'s answer, fetched by the gateway. Through the proxy unless the server is on this machine.

    A POST of ``body`` when one is given, else a GET.
    """
    host = urlsplit(url).hostname or ""
    asked = {} if body is None else {"body": body}
    if proxy is None or _is_loopback(host):
        return gateway.model_listing(url, rid, **asked)
    # This fetch belongs to no node, so it has a proxy identity of its own,
    # allowed the one host being asked.
    session_id = "model-listing/" + secrets.token_hex(8)
    token = secrets.token_urlsafe(32)
    proxy.register_session(session_id, token, allowlist=[host])
    try:
        return gateway.model_listing(url, rid, proxy=proxy.gateway_proxy_url(session_id, token), **asked)
    finally:
        proxy.end_session(session_id)


def _is_loopback(host: str) -> bool:
    if host.lower() == "localhost":
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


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
