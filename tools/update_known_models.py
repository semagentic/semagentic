#!/usr/bin/env python3
"""Check ``known_models.yaml`` against the current model catalog, and update it.

The catalog is models.dev (https://models.dev/api.json), an open catalog that
lists each provider's models with the provider's own list prices and token
limits. One JSON file covers OpenAI, Anthropic, Google and Fireworks, which is
why this reads it rather than each provider's pricing page: those pages are
rendered by script, differ in shape, and change without notice.

The file lists two kinds of model: the ones a task runs on, and the embedding
models an index is built with, marked ``kind: embedding``. Each kind is checked
against its own part of the catalog. A catalog model whose id contains ``embed``
is an embedding model. A model a task runs on is priced by its cached input
price, and an embedding model by its input price.

Run with no options to print a report and change nothing:

- price changes: a listed model whose price differs from the catalog
- limit differences: a listed model, other than an embedding model, whose context
  window or output limit differs.
  These are reported only, because the catalog's limits are often wrong. Its
  prices have matched the providers' pages, but its limits have not: it gave
  Gemini 4 Argon half its output limit, and for Fireworks models it gives the
  upstream lab's limits, where Fireworks allows output up to the full context
  window. Check a difference on the provider's model page
- not in catalog: a listed model the catalog does not have, or marks deprecated
- new models: catalog models released after the newest model listed for the same
  provider, or after ``--since``. Moving aliases (ids ending ``-latest``),
  deprecated models and models that do not write text are left out. New
  embedding models are listed apart, for each provider the file has one for

``--write`` puts the catalog's prices into the file and re-sorts each provider's
entries cheapest first, as the file's header asks, with the embedding entries
after the others. ``--add ID`` adds a catalog model to the file and implies
``--write``. Give the id as the file writes it: an embedding model's starts with
its provider, such as ``openai/text-embedding-3-large``. A new model's limits
come from the catalog, so check them on the provider's model page.

Entries without a price, such as the voice models, are priced by hand and left
alone. The file is edited as text, so its comments survive.

``tests/test_recent_models.py`` pins the shipped list and its order, so adding a
model or moving one fails those tests until they are updated to match.
"""

from __future__ import annotations

import argparse
import datetime
import http.client
import json
import re
import sys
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
        kind = EMBEDDING if entry.get("kind") == EMBEDDING else ""
        blocks.append(Block(chunk, str(entry.get("provider")), str(entry.get("model")),
                            entry.get(PRICE_FIELD[kind][0]), kind))
    return head, blocks, tail


def format_price(price: float) -> str:
    """A price as the file writes it: ``0.1``, ``1``, ``0.006``."""
    return f"{price:g}"


def set_price(block: Block, price: float) -> None:
    block.text = re.sub(rf"(?m)^(\s+{PRICE_FIELD[block.kind][0]}:).*$",
                        lambda match: f"{match.group(1)} {format_price(price)}", block.text)
    block.price = price


def sort_blocks(blocks: List[Block], catalog: dict) -> List[Block]:
    """Group by kind and then provider in the order each first appears, cheapest first within one.

    The embedding entries go after the others. The entry's own price decides,
    then the uncached input price. An entry with no price goes after the
    priced ones.
    """
    groups: Dict[tuple, List[Block]] = {}
    for block in sorted(blocks, key=lambda block: block.kind == EMBEDDING):
        groups.setdefault((block.kind, block.provider), []).append(block)

    def key(block: Block):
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
        if block.price is None:
            continue
        price = catalog_price(listed, block.kind)
        if price is not None and price != block.price:
            changes.append((block, price))
        if block.kind == EMBEDDING:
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


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--file", type=Path, default=DEFAULT_FILE,
                        help=f"the file to check (default: {DEFAULT_FILE})")
    parser.add_argument("--catalog", help="read the catalog from this saved file instead of downloading it")
    parser.add_argument("--since", type=datetime.date.fromisoformat,
                        help="list new models released after this date (YYYY-MM-DD)")
    parser.add_argument("--write", action="store_true",
                        help="put the catalog's prices into the file and re-sort it")
    parser.add_argument("--add", action="append", default=[], metavar="ID",
                        help="add this catalog model to the file; repeatable; implies --write")
    args = parser.parse_args(argv)

    catalog = fetch_catalog(args.catalog)
    text = args.file.read_bytes().decode("utf-8")
    head, blocks, tail = split_file(text)

    changes = report(blocks, catalog, args.since)
    if not (args.write or args.add):
        return 0

    for block, price in changes:
        set_price(block, price)
    listed_ids = {block.model for block in blocks}
    for model in args.add:
        if model in listed_ids:
            print(f"{model} is already listed", file=sys.stderr)
            continue
        blocks.append(new_block(catalog, model))
        listed_ids.add(model)

    updated = head + "".join(block.text for block in sort_blocks(blocks, catalog)) + tail
    if updated == text:
        print("\nThe file is up to date.")
        return 0
    # Binary mode, so the file keeps LF endings on Windows too.
    args.file.write_bytes(updated.encode("utf-8"))
    print(f"\nWrote {args.file}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
