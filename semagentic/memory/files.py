"""One user's memory folder: the profile, the fact files, and where the index goes.

```text
<user folder>/
    profile.md            the profile, rewritten whole
    facts/<fact_id>.md    one fact per file: YAML front matter, then the fact
    index.sqlite          built from facts/ by the dream
```

**Every write goes to a temporary file that is renamed into place**, so a
reader sees the old file whole or the new one whole. A temporary file ends in
``.tmp``, so neither a listing of facts nor an index build reads it.

**This module names every fact file.** A fact's id is made here, and an id
given back (to rewrite or delete a fact) must be one of this folder's ids, so
no caller supplies a path.
"""

from __future__ import annotations

import hashlib
import os
import re
import secrets
from dataclasses import dataclass, field, replace
from datetime import date, datetime, timezone
from pathlib import Path
from typing import List, Optional, Tuple

import yaml

from ..home import semagentic_home
from ..runtime.errors import MemoryStoreError

MEMORY_DIR = "memory"
PROFILE_FILE = "profile.md"
FACTS_DIR = "facts"
INDEX_FILE = "index.sqlite"
FACT_SUFFIX = ".md"

# What one fact may hold.
MAX_FACT_CHARS = 2000
MAX_CATEGORY_CHARS = 100
MAX_TAGS = 10
MAX_TAG_CHARS = 50

_FACT_ID = re.compile(r"f_[0-9a-f]{16}")
_USER_ID = re.compile(r"u_[0-9a-f]{16}")
_FRONT_KEYS = ("category", "tags", "occurred_at", "valid_until", "created_at", "updated_at", "source_conv")


@dataclass(frozen=True)
class Fact:
    """One saved fact: its text, and what its front matter says about it."""

    id: str
    text: str
    category: str = ""
    tags: Tuple[str, ...] = ()
    occurred_at: str = ""
    valid_until: str = ""
    created_at: str = ""
    updated_at: str = ""
    source_conv: str = ""
    # The SHA-256 of the file it was read from, which an index records for
    # each file it was built from. Empty for a fact not read from a file.
    sha256: str = field(default="", compare=False)

    def to_dict(self) -> dict:
        return {
            "id": self.id, "text": self.text, "category": self.category, "tags": list(self.tags),
            "occurred_at": self.occurred_at, "valid_until": self.valid_until,
            "created_at": self.created_at, "updated_at": self.updated_at, "source_conv": self.source_conv,
        }


@dataclass(frozen=True)
class FactFields:
    """What a caller gives to save a fact. The rest of its front matter is written here."""

    text: str
    category: str
    tags: Tuple[str, ...] = field(default_factory=tuple)
    occurred_at: str = ""
    valid_until: str = ""


# -- where ----------------------------------------------------------------------

def memory_root() -> Path:
    """Where this project keeps every user's memory. Not created here."""
    return semagentic_home() / MEMORY_DIR


def valid_user_id(user_id: object) -> bool:
    return isinstance(user_id, str) and _USER_ID.fullmatch(user_id) is not None


def new_user_id() -> str:
    return "u_" + secrets.token_hex(8)


def user_folder(user_id: str) -> Path:
    """The folder of one user's memory. Not created here."""
    if not valid_user_id(user_id):
        raise MemoryStoreError(f"{user_id!r} is not a user id", code="memory.files.user_id")
    return memory_root() / user_id


def facts_folder(folder: Path) -> Path:
    return folder / FACTS_DIR


def index_file(folder: Path) -> Path:
    return folder / INDEX_FILE


def valid_fact_id(fact_id: object) -> bool:
    return isinstance(fact_id, str) and _FACT_ID.fullmatch(fact_id) is not None


# -- the profile ----------------------------------------------------------------

def read_profile(folder: Path) -> str:
    """The profile's text, or ``""`` when none has been written."""
    try:
        return (folder / PROFILE_FILE).read_text(encoding="utf-8")
    except FileNotFoundError:
        return ""
    except (OSError, UnicodeDecodeError) as e:
        raise MemoryStoreError(f"could not read the profile: {e}", code="memory.files.profile_read") from e


def write_profile(folder: Path, text: str, max_chars: int) -> None:
    """Replace the profile with ``text``, which may be at most ``max_chars`` characters."""
    if not isinstance(text, str):
        raise MemoryStoreError("the profile must be text", code="memory.files.profile_text")
    if len(text) > max_chars:
        raise MemoryStoreError(f"the profile is {len(text)} characters, and may be at most {max_chars}",
                               code="memory.files.profile_too_long")
    _write_atomic(folder / PROFILE_FILE, text.strip() + "\n" if text.strip() else "")


# -- facts ----------------------------------------------------------------------

def read_facts(folder: Path) -> Tuple[List[Fact], List[str]]:
    """Every fact in the folder, newest change first, and a line for each file that could not be read.

    A fact deleted while the folder is read is left out.
    """
    directory = facts_folder(folder)
    try:
        names = sorted(os.listdir(directory))
    except FileNotFoundError:
        return [], []
    except OSError as e:
        raise MemoryStoreError(f"could not list the facts: {e}", code="memory.files.facts_list") from e
    facts: List[Fact] = []
    unreadable: List[str] = []
    for name in names:
        fact_id = name[:-len(FACT_SUFFIX)] if name.endswith(FACT_SUFFIX) else ""
        if not valid_fact_id(fact_id):
            continue
        try:
            data = (directory / name).read_bytes()
            fact = parse_fact(fact_id, data.decode("utf-8"))
        except FileNotFoundError:
            continue
        except (OSError, UnicodeDecodeError, MemoryStoreError) as e:
            unreadable.append(f"{name}: {e}")
            continue
        facts.append(replace(fact, sha256=hashlib.sha256(data).hexdigest()))
    facts.sort(key=lambda fact: (fact.updated_at, fact.id), reverse=True)
    return facts, unreadable


def read_fact(folder: Path, fact_id: str) -> Fact:
    path = fact_path(folder, fact_id)
    try:
        return parse_fact(fact_id, path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        raise MemoryStoreError(f"there is no fact {fact_id}", code="memory.files.fact_missing")
    except (OSError, UnicodeDecodeError) as e:
        raise MemoryStoreError(f"could not read fact {fact_id}: {e}", code="memory.files.fact_read") from e


def fact_path(folder: Path, fact_id: str) -> Path:
    """The file of fact ``fact_id``, which must be an id this module makes. It may not exist."""
    if not valid_fact_id(fact_id):
        raise MemoryStoreError(f"{fact_id!r} is not a fact id", code="memory.files.fact_id")
    return facts_folder(folder) / (fact_id + FACT_SUFFIX)


def save_fact(folder: Path, fields: FactFields, *, max_facts: int, source_conv: str,
              replaces_id: Optional[str] = None, now: Optional[datetime] = None) -> Fact:
    """Write a new fact, or rewrite fact ``replaces_id``. Returns the fact as written.

    A new fact is refused when the user already has ``max_facts``. A rewrite
    keeps its id and when it was first written.
    """
    stamp = _stamp(now or datetime.now(timezone.utc))
    checked = check_fact_fields(fields)
    if replaces_id is not None:
        old = read_fact(folder, replaces_id)
        fact = Fact(id=old.id, created_at=old.created_at, updated_at=stamp, source_conv=source_conv,
                    **_field_values(checked))
    else:
        if count_facts(folder) >= max_facts:
            raise MemoryStoreError(f"this user already has {max_facts} facts, the most they may have. "
                                   "Replace or delete one first", code="memory.files.facts_full")
        fact = Fact(id="f_" + secrets.token_hex(8), created_at=stamp, updated_at=stamp,
                    source_conv=source_conv, **_field_values(checked))
    facts_folder(folder).mkdir(parents=True, exist_ok=True)
    _write_atomic(fact_path(folder, fact.id), format_fact(fact))
    return fact


def delete_fact(folder: Path, fact_id: str) -> None:
    """Delete the file of fact ``fact_id``. No copy is kept."""
    path = fact_path(folder, fact_id)
    try:
        path.unlink()
    except FileNotFoundError:
        raise MemoryStoreError(f"there is no fact {fact_id}", code="memory.files.fact_missing")
    except OSError as e:
        raise MemoryStoreError(f"could not delete fact {fact_id}: {e}", code="memory.files.fact_delete") from e


def count_facts(folder: Path) -> int:
    try:
        return sum(1 for name in os.listdir(facts_folder(folder))
                   if name.endswith(FACT_SUFFIX) and valid_fact_id(name[:-len(FACT_SUFFIX)]))
    except FileNotFoundError:
        return 0
    except OSError as e:
        raise MemoryStoreError(f"could not list the facts: {e}", code="memory.files.facts_list") from e


def check_fact_fields(fields: FactFields) -> FactFields:
    """``fields`` with its text trimmed, or the error that says what is wrong with them."""
    text = fields.text.strip() if isinstance(fields.text, str) else ""
    if not text:
        raise MemoryStoreError("a fact needs text", code="memory.files.fact_text")
    if len(text) > MAX_FACT_CHARS:
        raise MemoryStoreError(f"a fact may be at most {MAX_FACT_CHARS} characters", code="memory.files.fact_too_long")
    category = fields.category.strip() if isinstance(fields.category, str) else ""
    if not category or len(category) > MAX_CATEGORY_CHARS or "\n" in category:
        raise MemoryStoreError(f"a fact needs a category of one line, at most {MAX_CATEGORY_CHARS} characters",
                               code="memory.files.fact_category")
    tags = tuple(tag.strip() for tag in fields.tags if isinstance(tag, str) and tag.strip())
    if len(tags) != len(fields.tags) or len(tags) > MAX_TAGS or any(
            len(tag) > MAX_TAG_CHARS or "\n" in tag for tag in tags):
        raise MemoryStoreError(f"a fact may have at most {MAX_TAGS} tags, each one line of at most "
                               f"{MAX_TAG_CHARS} characters", code="memory.files.fact_tags")
    return FactFields(text=text, category=category, tags=tags,
                      occurred_at=_when(fields.occurred_at, "occurred_at"),
                      valid_until=_when(fields.valid_until, "valid_until"))


# -- the file format --------------------------------------------------------------

def format_fact(fact: Fact) -> str:
    """A fact as its file holds it: YAML front matter between ``---`` lines, then the fact."""
    front = {
        "category": fact.category,
        "tags": list(fact.tags),
        "occurred_at": fact.occurred_at,
        "valid_until": fact.valid_until,
        "created_at": fact.created_at,
        "updated_at": fact.updated_at,
        "source_conv": fact.source_conv,
    }
    dumped = yaml.safe_dump(front, sort_keys=False, allow_unicode=True, default_flow_style=None)
    return f"---\n{dumped}---\n{fact.text}\n"


def parse_fact(fact_id: str, raw: str) -> Fact:
    """The fact a file holds, or the error that says what is wrong with it."""
    if not raw.startswith("---\n"):
        raise MemoryStoreError("the file does not start with front matter", code="memory.files.fact_format")
    end = raw.find("\n---\n", 3)
    if end < 0:
        raise MemoryStoreError("the file's front matter has no end", code="memory.files.fact_format")
    try:
        front = yaml.safe_load(raw[4:end + 1]) or {}
    except yaml.YAMLError as e:
        raise MemoryStoreError(f"the file's front matter is not YAML: {e}", code="memory.files.fact_format") from e
    if not isinstance(front, dict) or set(front) - set(_FRONT_KEYS):
        raise MemoryStoreError("the file's front matter has keys a fact does not have",
                               code="memory.files.fact_format")
    tags = front.get("tags") or []
    if not isinstance(tags, list):
        raise MemoryStoreError("the file's tags are not a list", code="memory.files.fact_format")
    values = {key: front.get(key) for key in _FRONT_KEYS if key != "tags"}
    if any(value is not None and not isinstance(value, (str, date)) for value in values.values()):
        raise MemoryStoreError("the file's front matter values are not text", code="memory.files.fact_format")
    return Fact(
        id=fact_id,
        text=raw[end + 5:].strip(),
        tags=tuple(str(tag) for tag in tags),
        **{key: _text_value(value) for key, value in values.items()},
    )


# -- inside -----------------------------------------------------------------------

def _field_values(fields: FactFields) -> dict:
    return {"text": fields.text, "category": fields.category, "tags": fields.tags,
            "occurred_at": fields.occurred_at, "valid_until": fields.valid_until}


def _when(value: str, name: str) -> str:
    """An ISO-8601 date or time as given, or ``""``, or the error that says it is neither."""
    if not value:
        return ""
    if not isinstance(value, str):
        raise MemoryStoreError(f"{name} must be an ISO-8601 date or time", code="memory.files.fact_date")
    text = value.strip()
    try:
        datetime.fromisoformat(text[:-1] + "+00:00" if text.endswith("Z") else text)
    except ValueError:
        raise MemoryStoreError(f"{name} must be an ISO-8601 date or time, such as 2026-12-10 or "
                               "2026-12-10T15:00:00Z", code="memory.files.fact_date")
    return text


def _text_value(value) -> str:
    """A front matter value as text. YAML reads an unquoted date or time, as a person may write one, as a date."""
    if value is None:
        return ""
    if isinstance(value, str):
        return value
    return value.isoformat()


def _stamp(value: datetime) -> str:
    return value.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _write_atomic(path: Path, text: str) -> None:
    """Write ``text`` to ``path`` through a temporary file renamed over it."""
    temporary = path.with_name(f".{path.stem}.{secrets.token_hex(4)}.tmp")
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        with open(temporary, "wb") as stream:
            stream.write(text.encode("utf-8"))
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
    except OSError as e:
        raise MemoryStoreError(f"could not write {path.name}: {e}", code="memory.files.write") from e
    finally:
        try:
            temporary.unlink()
        except OSError:
            pass

