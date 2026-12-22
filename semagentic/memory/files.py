"""One visitor's memory folder: the profile, the fact files, and where the index goes.

```text
<visitor folder>/
    profile.md            the profile, rewritten whole
    facts/<fact_id>.md    one fact per file: YAML front matter, then the fact
    facts.rev             revision of the facts for a build to check
    consolidated.sha256  snapshot of facts after consolidation
    index.sqlite          built from facts/ during compaction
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
import heapq
import os
import re
import secrets
from contextlib import ExitStack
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
FACTS_REVISION = "facts.rev"
CONSOLIDATED = "consolidated.sha256"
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
    """Where this project keeps every visitor's memory. Not created here."""
    return semagentic_home() / MEMORY_DIR


def valid_user_id(user_id: object) -> bool:
    return isinstance(user_id, str) and _USER_ID.fullmatch(user_id) is not None


def new_user_id() -> str:
    return "u_" + secrets.token_hex(8)


def user_folder(user_id: str) -> Path:
    """The folder of one visitor's memory. Not created here."""
    if not valid_user_id(user_id):
        raise MemoryStoreError(f"{user_id!r} is not a user id", code="memory.files.user_id")
    return memory_root() / user_id


def facts_folder(folder: Path) -> Path:
    return folder / FACTS_DIR


def index_file(folder: Path) -> Path:
    return folder / INDEX_FILE


def valid_fact_id(fact_id: object) -> bool:
    return isinstance(fact_id, str) and _FACT_ID.fullmatch(fact_id) is not None


def write_lock(folder: Path) -> ExitStack:
    """Serialize writers in root and the gateway on the visitor's directory.

    Each writer opens its own descriptor. The lock spans the checks and the
    write, and stays on the directory when the destination file is replaced.
    """
    try:
        import fcntl

        with ExitStack() as stack:
            fd = os.open(folder, os.O_RDONLY | os.O_DIRECTORY)
            stack.callback(os.close, fd)
            fcntl.flock(fd, fcntl.LOCK_EX)
            # Root may have removed the folder while this writer waited.
            if not os.path.samestat(os.fstat(fd), folder.stat()):
                raise MemoryStoreError("the memory folder changed", code="memory.files.folder_changed")
            return stack.pop_all()
    except (ImportError, OSError) as e:
        raise MemoryStoreError(f"could not lock the visitor's memory: {e}", code="memory.files.lock") from e


def read_marker(path: Path) -> str:
    try:
        return path.read_text(encoding="ascii").strip()
    except FileNotFoundError:
        return ""
    except (OSError, UnicodeError) as e:
        raise MemoryStoreError(f"could not read {path.name}: {e}", code="memory.files.marker") from e


def facts_revision(folder: Path) -> str:
    return read_marker(folder / FACTS_REVISION)


def facts_digest(folder: Path) -> str:
    """Fingerprint the Markdown files independently of the search index, including edits made by hand."""
    digest = hashlib.sha256()
    try:
        directory = facts_folder(folder)
        for path in sorted(directory.glob("*" + FACT_SUFFIX)):
            if valid_fact_id(path.stem):
                try:
                    data = path.read_bytes()
                except FileNotFoundError:
                    continue
                digest.update(path.stem.encode("ascii"))
                digest.update(hashlib.sha256(data).digest())
    except OSError as e:
        raise MemoryStoreError(f"could not check the facts: {e}", code="memory.files.digest") from e
    return digest.hexdigest()


def _changing_facts(folder: Path, *, discard_index: bool) -> None:
    """Invalidate before committing. An interrupted write can cost a rebuild, never leave an old index live."""
    _write_atomic(folder / FACTS_REVISION, secrets.token_hex(16) + "\n")
    if discard_index:
        try:
            index_file(folder).unlink(missing_ok=True)
        except OSError as e:
            raise MemoryStoreError(f"could not discard the memory index: {e}", code="memory.files.discard_index") from e


def mark_consolidated(folder: Path, digest: str) -> None:
    """Save the digest of a successful consolidation while holding the writer lock."""
    _write_atomic(folder / CONSOLIDATED, digest + "\n")


# -- the profile ----------------------------------------------------------------

def read_profile(folder: Path) -> str:
    """The profile's text, or ``""`` when none has been written."""
    try:
        return (folder / PROFILE_FILE).read_text(encoding="utf-8")
    except FileNotFoundError:
        return ""
    except (OSError, UnicodeDecodeError) as e:
        raise MemoryStoreError(f"could not read the profile: {e}", code="memory.files.profile_read") from e


def profile_revision(text: str) -> str:
    """Identify the profile a writer read without keeping another copy."""
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def write_profile(folder: Path, text: str, max_chars: int, *, expected_revision: str) -> str:
    """Replace the profile if it still matches the writer's copy. Return the new revision."""
    if not isinstance(text, str):
        raise MemoryStoreError("the profile must be text", code="memory.files.profile_text")
    if len(text) > max_chars:
        raise MemoryStoreError(f"the profile is {len(text)} characters, and may be at most {max_chars}",
                               code="memory.files.profile_too_long")
    # Match the newline handling of read_profile so the next edit compares equal.
    saved = text.strip().replace("\r\n", "\n").replace("\r", "\n")
    if saved:
        saved += "\n"
    with write_lock(folder):
        if profile_revision(read_profile(folder)) != expected_revision:
            raise MemoryStoreError("the profile has changed since it was read",
                                   code="memory.files.profile_changed")
        _write_atomic(folder / PROFILE_FILE, saved)
    return profile_revision(saved)


# -- facts ----------------------------------------------------------------------

def read_facts(folder: Path, *, latest_files: Optional[int] = None) -> Tuple[List[Fact], List[str]]:
    """Every fact in the folder, newest change first, and a line for each file that could not be read.

    A chat starting without a profile can limit parsing to the most recently written files.
    A fact deleted while the folder is read is left out.
    """
    directory = facts_folder(folder)
    try:
        if latest_files is None:
            names = sorted(os.listdir(directory))
        else:
            with os.scandir(directory) as entries:
                newest = heapq.nlargest(latest_files, _fact_changes(entries))
            names = [name for _, name in newest]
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


def _fact_changes(entries):
    """Atomic saves give each new or replaced fact file a fresh modification time."""
    for entry in entries:
        if entry.name.endswith(FACT_SUFFIX) and valid_fact_id(entry.name[:-len(FACT_SUFFIX)]):
            try:
                yield entry.stat(follow_symlinks=False).st_mtime_ns, entry.name
            except FileNotFoundError:
                continue


def read_fact(folder: Path, fact_id: str) -> Fact:
    return parse_fact(fact_id, read_fact_markdown(folder, fact_id))


def read_fact_markdown(folder: Path, fact_id: str) -> str:
    """Read the original Markdown, including the YAML front matter."""
    path = fact_path(folder, fact_id)
    try:
        return path.read_text(encoding="utf-8")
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

    A new fact is refused when the visitor already has ``max_facts``. A rewrite
    keeps its id and when it was first written.
    """
    checked = check_fact_fields(fields)
    with write_lock(folder):
        stamp = _stamp(now or datetime.now(timezone.utc))
        if replaces_id is not None:
            old = read_fact(folder, replaces_id)
            fact = Fact(id=old.id, created_at=old.created_at, updated_at=stamp, source_conv=source_conv,
                        **_field_values(checked))
        else:
            if count_facts(folder) >= max_facts:
                raise MemoryStoreError(f"this visitor already has {max_facts} facts, the most they may have. "
                                       "Replace or delete one first", code="memory.files.facts_full")
            fact = Fact(id="f_" + secrets.token_hex(8), created_at=stamp, updated_at=stamp,
                        source_conv=source_conv, **_field_values(checked))
        _changing_facts(folder, discard_index=replaces_id is not None)
        _write_atomic(fact_path(folder, fact.id), format_fact(fact))
    return fact


def delete_fact(folder: Path, fact_id: str) -> None:
    """Remove one fact and discard the index that may still contain it."""
    path = fact_path(folder, fact_id)
    try:
        with write_lock(folder):
            path.stat()
            _changing_facts(folder, discard_index=True)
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
        path.parent.mkdir(exist_ok=True)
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
