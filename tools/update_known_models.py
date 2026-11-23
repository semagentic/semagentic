#!/usr/bin/env python3
"""Check ``known_models.yaml`` against the current model catalog, and update it.

The catalog is models.dev (https://models.dev/api.json), an open catalog that
lists each provider's models with prices, token limits, and reasoning options.
One JSON file covers OpenAI, Anthropic, Google, Fireworks and Mistral, which is
why this reads it rather than each provider's pricing page: those pages are
rendered by script, differ in shape, and change without notice.

The file lists two kinds of model: the ones a task runs on, and the embedding
models an index is built with, marked ``kind: embedding``. Each kind is checked
against its own part of the catalog. A catalog model whose id contains ``embed``
is an embedding model. A model a task runs on is priced by its cached input
price, and an embedding model by its input price.

Run with no options to print a report and change nothing:

- price and thinking changes reported by the catalog
- limit differences: a listed model, other than an embedding model, whose context
  window or output limit differs.
  These are reported by default, because the catalog's limits can be wrong. Its
  prices have matched the providers' pages, but its limits have not: it gave
  Gemini 4 Argon half its output limit, and for Fireworks models it gives the
  upstream lab's limits, where Fireworks allows output up to the full context
  window. Check a difference on the provider's model page
- not in catalog: a listed model the catalog does not have, or marks deprecated
- new models: catalog models released after the newest model listed for the same
  provider, or after ``--since``. Moving aliases (ids ending ``-latest``),
  deprecated models and models that do not write text are left out. New
  embedding models are listed apart, for each provider the file has one for

``--write`` refreshes prices and model capabilities and re-sorts each provider's
entries cheapest first, as the file's header asks, with the embedding entries
after the others. ``--add ID`` adds a catalog model to the file and implies
``--write``. Give the id as the file writes it: an embedding model's starts with
its provider, such as ``openai/text-embedding-3-large``. A new model's limits
come from the catalog, so check them on the provider's model page.

``--write-limits`` also applies the catalog's token limits. ``--metadata FILE``
reads a YAML mapping from model id to fields to apply after catalog updates,
for example, provider-verified defaults or limits and project-specific labels.
Run with ``--write`` to apply the metadata.

Entries without a price, such as the voice models, are priced by hand. The file
is edited as text, so its comments survive.

``tests/test_recent_models.py`` pins the shipped list and its order, so adding a
model or moving one fails those tests until they are updated to match.
"""

from __future__ import annotations

import argparse
import datetime
import http.client
import json
import re
import stat
import sys
import tempfile
import urllib.request
from dataclasses import dataclass
from pathlib import Path
from typing import Dict, List, Optional

import yaml

CATALOG_URL = "https://models.dev/api.json"
DEFAULT_FILE = Path(__file__).resolve().parent.parent / "semagentic" / "known_models.yaml"

# The catalog's key for each provider named in the file.
CATALOG_PROVIDER = {
    "OpenAI": "openai",
    "Anthropic": "anthropic",
    "Google": "google",
    "Fireworks": "fireworks-ai",
    "Mistral": "mistral",
}

# The routing prefix a provider's ids carry in the file and not in the catalog.
# An embedding model's id always starts with its provider in lower case.
ID_PREFIX = {"Mistral": "mistral/"}

EMBEDDING = "embedding"
UNLISTED = "unlisted"

# The field each kind of entry is priced by, and the catalog's name for that price.
PRICE_FIELD = {"": ("cached_input_price", "cache_read"), EMBEDDING: ("input_price", "input")}

# The reply budget a new entry starts with, matching the entries already listed.
DEFAULT_OUTPUT_TOKENS = 32768


@dataclass
class Block:
    """One entry of the file: its text and the fields read from it."""

    text: str
    provider: str
    model: str
    price: Optional[float]
    # "" for a model a task runs on, EMBEDDING for an embedding model.
    kind: str = ""

    def fields(self) -> dict:
        return yaml.safe_load(self.text)[0]


def fetch_catalog(source: Optional[str]) -> dict:
    """Read the catalog from a saved file, or download it."""
    if source:
        return json.loads(Path(source).read_text(encoding="utf-8"))
    request = urllib.request.Request(CATALOG_URL, headers={"User-Agent": "semagentic-update-known-models"})
    try:
        with urllib.request.urlopen(request, timeout=60) as response:
            return json.loads(response.read().decode("utf-8"))
    except (OSError, http.client.HTTPException, ValueError) as error:
        raise SystemExit(f"could not read the catalog at {CATALOG_URL}: {error}")


def is_embedding(model: str) -> bool:
    """Whether a catalog id names an embedding model."""
    return "embed" in model.lower()


def catalog_models(catalog: dict, provider: str, kind: str = "") -> Dict[str, dict]:
    """The catalog's models of one kind for a provider named in the file, by the id the file uses."""
    key = CATALOG_PROVIDER.get(provider)
    models = catalog.get(key, {}).get("models", {}) if key else {}
    prefix = provider.lower() + "/" if kind == EMBEDDING else ID_PREFIX.get(provider, "")
    return {prefix + model: listed for model, listed in models.items() if is_embedding(model) == (kind == EMBEDDING)}


def catalog_price(listed: dict, kind: str) -> Optional[float]:
    return listed.get("cost", {}).get(PRICE_FIELD[kind][1])


def split_file(text: str):
    """Cut the file into the text before the entries, the entries, and the text after.

    An entry starts at a line ``  - provider:``. The entries end at the first
    line after them that starts in the first column and is not a comment.
    """
    lines = text.splitlines(keepends=True)
    try:
        start = next(i for i, line in enumerate(lines) if line.rstrip() == "models:") + 1
    except StopIteration:
        raise SystemExit("the file has no 'models:' line")
    end = next((i for i in range(start, len(lines))
                if lines[i][:1] not in ("", " ", "#", "\n")), len(lines))
    head, tail = "".join(lines[:start]), "".join(lines[end:])

    chunks: List[str] = []
    for line in lines[start:end]:
        if line.startswith("  - provider:") or not chunks:
            chunks.append(line)
        else:
            chunks[-1] += line

    blocks = []
    for chunk in chunks:
        # Entries are reordered, so each must end its own last line.
        chunk = chunk if chunk.endswith("\n") else chunk + "\n"
        data = yaml.safe_load(chunk)
        if not isinstance(data, list) or not isinstance(data[0], dict):
            raise SystemExit(f"cannot read this entry:\n{chunk}")
        entry = data[0]
        kind = entry.get("kind") or ""
        blocks.append(Block(chunk, str(entry.get("provider")), str(entry.get("model")),
                            entry.get(PRICE_FIELD[kind][0]) if kind in PRICE_FIELD else None, kind))
    return head, blocks, tail


def format_price(price: float) -> str:
    """A price as the file writes it: ``0.1``, ``1``, ``0.006``."""
    return f"{price:g}"


def set_price(block: Block, price: float) -> None:
    set_field(block, PRICE_FIELD[block.kind][0], price)
    block.price = price


def set_field(block: Block, name: str, value) -> None:
    """Update one entry field, leaving the other fields and their comments in place."""
    current = block.fields()
    if name in current and current[name] == value:
        return
    if name in {"cached_input_price", "input_price"} and isinstance(value, (int, float)):
        dumped = f"{name}: {format_price(value)}\n"
    else:
        dumped = yaml.safe_dump({name: value}, sort_keys=False)
    field = "".join("    " + line for line in dumped.splitlines(keepends=True))
    pattern = re.compile(rf"(?m)^    {re.escape(name)}:[^\n]*(?:\n(?: {{6,}}[^\n]*|    -[^\n]*))*\n")
    block.text, replaced = pattern.subn(lambda _: field, block.text, count=1)
    if not replaced:
        body = block.text.rstrip("\n")
        block.text = body + "\n" + field + block.text[len(body) + 1:]


def catalog_capabilities(block: Block, listed: dict, current: dict) -> dict:
    """Read endpoint options, keeping defaults and off modes the catalog omits."""
    options = listed.get("reasoning_options") or []
    effort = next((option for option in options if option.get("type") == "effort"), {})
    accepted = effort.get("values") or []
    levels = list(dict.fromkeys(level for level in accepted if isinstance(level, str) and level not in ("none", "off")))
    budget = any(option.get("type") == "budget_tokens" for option in options)
    toggle = any(option.get("type") == "toggle" for option in options)
    previous = current.get("thinking")
    if not isinstance(previous, dict):
        previous = {}
    off_mode = previous.get("off_mode")
    updates = {}
    if levels or budget or toggle:
        updates["thinking"] = {
            "mode": "manual" if budget else "adaptive",
            "can_disable": budget or toggle or "none" in accepted or "off" in accepted or off_mode == "between_tools",
            "supports_budget": budget or (block.provider in ("OpenAI", "Fireworks") and "low" in levels),
        }
        if off_mode:
            updates["thinking"]["off_mode"] = off_mode
        if levels:
            updates["thinking"]["levels"] = levels
            default = effort.get("default", previous.get("default_level"))
            if default in levels:
                updates["thinking"]["default_level"] = default
    elif listed.get("reasoning") is False and "thinking" in current:
        updates["thinking"] = None
    if block.provider == "Anthropic" and isinstance(listed.get("temperature"), bool):
        updates["supports_temperature"] = listed["temperature"]
    return updates


def sort_blocks(blocks: List[Block], catalog: dict) -> List[Block]:
    """Group by kind and then provider in the order each first appears, cheapest first within one.

    The embedding entries go after the others. The entry's own price decides,
    then the uncached input price. An entry with no price goes after the
    priced ones.
    """
    groups: Dict[tuple, List[Block]] = {}
    kind_order = {"": 0, EMBEDDING: 1, UNLISTED: 2}
    for block in sorted(blocks, key=lambda block: kind_order.get(block.kind, 3)):
        groups.setdefault((block.kind, block.provider), []).append(block)

    def key(block: Block):
        if block.kind not in PRICE_FIELD:
            return (True, 0, float("inf"))
        listed = catalog_models(catalog, block.provider, block.kind).get(block.model, {})
        uncached = listed.get("cost", {}).get("input")
        return (block.price is None, block.price or 0, float("inf") if uncached is None else uncached)

    return [block for group in groups.values() for block in sorted(group, key=key)]


def new_block(catalog: dict, model: str) -> Block:
    """A file entry for a catalog model, from the catalog's limits and price."""
    kind = EMBEDDING if is_embedding(model) else ""
    for provider in CATALOG_PROVIDER:
        listed = catalog_models(catalog, provider, kind).get(model)
        if listed:
            break
    else:
        raise SystemExit(f"{model} is not in the catalog for {', '.join(CATALOG_PROVIDER)}")

    if kind == EMBEDDING:
        lines = [f"  - provider: {provider}", f"    model: {model}", f"    kind: {EMBEDDING}",
                 f"    label: {model.split('/', 1)[1]}"]
        price = catalog_price(listed, kind)
        if price is None:
            print(f"warning: {model} has no input price; add cost_band and cost_note by hand", file=sys.stderr)
        else:
            lines.append(f"    input_price: {format_price(price)}")
        return Block("\n".join(lines) + "\n", provider, model, price, kind)

    limit = listed.get("limit", {})
    if not limit.get("context") or not limit.get("output"):
        raise SystemExit(f"the catalog gives no token limits for {model}")
    lines = [f"  - provider: {provider}", f"    model: {model}"]
    if "/" in model:
        lines.append(f"    label: {model.rsplit('/', 1)[1]}")
    lines += [
        f"    context_window: {limit['context']}",
        f"    max_output_tokens: {limit['output']}",
        f"    default_output_tokens: {min(DEFAULT_OUTPUT_TOKENS, limit['output'])}",
    ]
    price = listed.get("cost", {}).get("cache_read")
    if price is None:
        print(f"warning: {model} has no cached input price; add cost_band and cost_note by hand",
              file=sys.stderr)
    else:
        lines.append(f"    cached_input_price: {format_price(price)}")
    return Block("\n".join(lines) + "\n", provider, model, price)


def report(blocks: List[Block], catalog: dict, since: Optional[datetime.date]) -> List[tuple]:
    """Print how the file differs from the catalog. Returns the price changes."""
    changes, limits, missing, deprecated = [], [], [], []

    newest: Dict[tuple, str] = {}

    for block in blocks:
        group = (block.kind, block.provider)
        models = catalog_models(catalog, block.provider, block.kind)
        listed = models.get(block.model)
        if listed is None:
            missing.append(block)
            continue
        released = listed.get("release_date") or ""
        newest[group] = max(newest.get(group, ""), released)
        if listed.get("status") == "deprecated":
            deprecated.append(block)
        if block.price is not None and block.kind in PRICE_FIELD:
            price = catalog_price(listed, block.kind)
            if price is not None and price != block.price:
                changes.append((block, price))
        if block.kind:
            continue
        entry = yaml.safe_load(block.text)[0]
        for field, catalog_field in (("context_window", "context"), ("max_output_tokens", "output")):
            value = listed.get("limit", {}).get(catalog_field)
            if value and entry.get(field) != value:
                limits.append((block, field, entry.get(field), value))

    def section(title, rows):
        print(f"\n{title}:")
        for row in rows or ["  none"]:
            print(row)

    print(f"Catalog: {CATALOG_URL}")
    section("Price changes (US$ per million tokens: cached input, or input for an embedding model)", [
        f"  {b.provider:10} {b.model:55} {format_price(b.price)} -> {format_price(p)}" for b, p in changes])
    section("Limit differences (reported only; check the provider's model page)", [
        f"  {b.provider:10} {b.model:55} {field} {ours}, catalog {theirs}" for b, field, ours, theirs in limits])
    section("Not in the catalog (check by hand)", [
        f"  {b.provider:10} {b.model}" + ("  (priced by hand)" if b.price is None else "") for b in missing])
    section("Deprecated in the catalog", [f"  {b.provider:10} {b.model}" for b in deprecated])

    listed_ids = {block.model for block in blocks}
    after_what = f" (released after {since})" if since else " (released after the newest listed for the provider)"
    for kind, title in (("", "New models not listed"), (EMBEDDING, "New embedding models not listed")):
        rows = []
        for provider in dict.fromkeys(block.provider for block in blocks if block.kind == kind):
            after = since.isoformat() if since else newest.get((kind, provider), "")
            candidates = []
            for model, listed in catalog_models(catalog, provider, kind).items():
                released = listed.get("release_date") or ""
                if (model in listed_ids or model.endswith("-latest") or released <= after
                        or listed.get("status") == "deprecated"
                        or "text" not in listed.get("modalities", {}).get("output", [])):
                    continue
                candidates.append((released, model, listed))
            for released, model, listed in sorted(candidates):
                cost, limit = listed.get("cost", {}), listed.get("limit", {})
                if kind == EMBEDDING:
                    rows.append(f"  {provider:10} {model:55} {released}  input {cost.get('input', '-')}"
                                f"  context {limit.get('context', '-')}")
                    continue
                cached = cost.get("cache_read")
                rows.append(f"  {provider:10} {model:55} {released}  cached {'-' if cached is None else format_price(cached)}"
                            f"  input {cost.get('input', '-')}  context {limit.get('context', '-')}"
                            f"  output {limit.get('output', '-')}")
        section(title + after_what, rows)
    return changes


def model_updates(blocks: List[Block], catalog: dict, metadata: dict, write_limits: bool) -> list:
    """Compare catalog and supplied fields for the exact model IDs in the file."""
    changes = []
    for block in blocks:
        current = block.fields()
        listed = catalog_models(catalog, block.provider, block.kind).get(block.model, {})
        fields = catalog_capabilities(block, listed, current) if block.kind in ("", UNLISTED) else {}
        if write_limits and not block.kind:
            limit = listed.get("limit", {})
            for field, catalog_field in (("context_window", "context"), ("max_output_tokens", "output")):
                if limit.get(catalog_field):
                    fields[field] = limit[catalog_field]
        model_metadata = metadata.get(block.model, {})
        thinking_override = model_metadata.get("thinking")
        if isinstance(thinking_override, dict):
            thinking = fields.get("thinking", current.get("thinking"))
            model_metadata = {
                **model_metadata,
                "thinking": {**(thinking if isinstance(thinking, dict) else {}), **thinking_override},
            }
        fields.update(model_metadata)
        output = fields.get("max_output_tokens")
        if "default_output_tokens" not in fields and output and output < current.get("default_output_tokens", output):
            fields["default_output_tokens"] = output
        for field, value in fields.items():
            if field not in current or current[field] != value:
                changes.append((block, field, value))
    return changes


def read_metadata(path: Optional[Path]) -> dict:
    if path is None:
        return {}
    data = yaml.safe_load(path.read_bytes())
    if not isinstance(data, dict) or not all(
        isinstance(model, str) and isinstance(fields, dict)
        and all(isinstance(field, str) and re.fullmatch(r"[a-z_]+", field)
                and field not in ("provider", "model", "kind") for field in fields)
        for model, fields in data.items()
    ):
        raise SystemExit("metadata must map model IDs to fields other than provider, model and kind")
    return data


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--file", type=Path, default=DEFAULT_FILE,
                        help=f"the file to check (default: {DEFAULT_FILE})")
    parser.add_argument("--catalog", help="read the catalog from this saved file instead of downloading it")
    parser.add_argument("--since", type=datetime.date.fromisoformat,
                        help="list new models released after this date (YYYY-MM-DD)")
    parser.add_argument("--write", action="store_true",
                        help="refresh catalog prices and capabilities and re-sort the file")
    parser.add_argument("--write-limits", action="store_true",
                        help="also apply the catalog's context and output limits; implies --write")
    parser.add_argument("--metadata", type=Path, metavar="FILE",
                        help="read model fields from a YAML mapping keyed by model ID")
    parser.add_argument("--add", action="append", default=[], metavar="ID",
                        help="add this catalog model to the file; repeatable; implies --write")
    args = parser.parse_args(argv)

    catalog = fetch_catalog(args.catalog)
    metadata = read_metadata(args.metadata)
    text = args.file.read_bytes().decode("utf-8")
    head, blocks, tail = split_file(text)

    changes = report(blocks, catalog, args.since)
    listed_ids = {block.model for block in blocks}
    for model in args.add:
        if model in listed_ids:
            print(f"{model} is already listed", file=sys.stderr)
            continue
        blocks.append(new_block(catalog, model))
        listed_ids.add(model)

    if unknown := metadata.keys() - listed_ids:
        raise SystemExit(f"metadata names models missing from the file: {', '.join(sorted(unknown))}")
    updates = model_updates(blocks, catalog, metadata, args.write_limits)
    print("\nModel field changes:")
    for block, field, value in updates:
        print(f"  {block.model}  {field}: {json.dumps(value)}")
    if not updates:
        print("  none")
    if not (args.write or args.write_limits or args.add):
        return 0

    for block, price in changes:
        if PRICE_FIELD[block.kind][0] not in metadata.get(block.model, {}):
            set_price(block, price)
    for block, field, value in updates:
        if block.kind in PRICE_FIELD and field == PRICE_FIELD[block.kind][0]:
            block.price = value
        set_field(block, field, value)

    updated = head + "".join(block.text for block in sort_blocks(blocks, catalog)) + tail
    if updated == text:
        print("\nThe file is up to date.")
        return 0
    yaml.safe_load(updated)
    target = args.file.resolve()
    with tempfile.TemporaryDirectory(dir=target.parent) as staging:
        replacement = Path(staging) / target.name
        # Binary mode keeps LF endings. Rename gives readers a complete catalog.
        replacement.write_bytes(updated.encode("utf-8"))
        replacement.chmod(stat.S_IMODE(target.stat().st_mode))
        replacement.replace(target)
    print(f"\nWrote {args.file}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
