"""Split Markdown and plain text into the chunks an index holds.

A chunk is a run of whole paragraphs from one file, small enough that several
fit in a model's context and large enough to carry a thought. It records the
lines it came from, so a search result can point a reader at the file.

Sizes are counted in characters, about four to a token, because nothing here
has a tokenizer and the limit does not need to be exact.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import List, Tuple

# About 400 tokens a chunk, and about 80 repeated at the start of the next, so a
# passage that straddles two chunks is whole in one of them.
CHUNK_CHARS = 1600
OVERLAP_CHARS = 320

MARKDOWN_SUFFIXES = (".md", ".markdown")
# The files an index reads. Any other file in the folder stays a plain source.
INDEXED_SUFFIXES = MARKDOWN_SUFFIXES + (".txt",)

_HEADING = re.compile(r"^(#{1,6})\s+(.*?)\s*#*\s*$")
_FENCE = re.compile(r"^\s*(```|~~~)")


@dataclass(frozen=True)
class Chunk:
    """One passage of one file. Lines are counted from 1 and both ends are included."""

    path: str
    start_line: int
    end_line: int
    # The Markdown headings the passage sits under, outermost first, joined with " > ".
    heading: str
    text: str


def is_indexed(path: str) -> bool:
    return path.lower().endswith(INDEXED_SUFFIXES)


# One paragraph, or one piece of a paragraph too long for a chunk: its first and
# last line, the headings it sits under, and its text.
_Block = Tuple[int, int, str, str]


def _blocks(path: str, text: str) -> List[_Block]:
    """The paragraphs of ``text``, each with the headings above it.

    A heading starts a paragraph of its own, so it stays with the text under it.
    Headings are read only from Markdown, and not inside a fenced code block,
    where a line starting with ``#`` is a comment.
    """
    markdown = path.lower().endswith(MARKDOWN_SUFFIXES)
    blocks: List[_Block] = []
    headings: List[Tuple[int, str]] = []
    pending: List[str] = []
    start = 0
    fenced = False

    def close() -> None:
        if pending:
            trail = " > ".join(title for _, title in headings)
            blocks.extend(_split_long(start, trail, pending))
            pending.clear()

    for number, line in enumerate(text.splitlines(), start=1):
        if markdown and _FENCE.match(line):
            fenced = not fenced
        heading = _HEADING.match(line) if markdown and not fenced else None
        if heading:
            close()
            level = len(heading.group(1))
            headings[:] = [entry for entry in headings if entry[0] < level]
            headings.append((level, heading.group(2)))
        if not line.strip():
            close()
            continue
        if not pending:
            start = number
        pending.append(line)
    close()
    return blocks


def _split_long(start: int, trail: str, lines: List[str]) -> List[_Block]:
    """One paragraph, starting at line ``start``, as blocks no longer than a chunk.

    Split between lines where it can be. A single line longer than a chunk is
    cut by length, and each piece keeps that line's number.
    """
    blocks: List[_Block] = []
    held: List[str] = []
    first = start

    def close() -> None:
        if held:
            blocks.append((first, first + len(held) - 1, trail, "\n".join(held)))
            held.clear()

    for number, line in enumerate(lines, start=start):
        if len(line) > CHUNK_CHARS:
            close()
            blocks.extend(
                (number, number, trail, line[at:at + CHUNK_CHARS]) for at in range(0, len(line), CHUNK_CHARS)
            )
            continue
        if held and sum(len(entry) + 1 for entry in held) + len(line) > CHUNK_CHARS:
            close()
        if not held:
            first = number
        held.append(line)
    close()
    return blocks


def chunk_text(path: str, text: str) -> List[Chunk]:
    """The chunks of one file's ``text``. ``path`` is recorded on each and says whether it is Markdown.

    Paragraphs are packed into a chunk until the next one would not fit. A new
    heading starts a new chunk, so a chunk never joins two sections. A heading
    with no text of its own stays with the section below it. Within a section,
    the next chunk starts with the last paragraphs of the one before.
    """
    markdown = path.lower().endswith(MARKDOWN_SUFFIXES)
    chunks: List[Chunk] = []
    held: List[_Block] = []

    def flush() -> None:
        if held:
            chunks.append(Chunk(
                path=path, start_line=held[0][0], end_line=held[-1][1], heading=held[-1][2],
                text="\n\n".join(block[3] for block in held),
            ))

    for block in _blocks(path, text):
        if held and block[2] != held[-1][2]:
            if not (markdown and all(_HEADING.match(entry[3]) for entry in held)):
                flush()
                held = []
        elif held and sum(len(entry[3]) + 2 for entry in held) + len(block[3]) > CHUNK_CHARS:
            flush()
            held = _overlap(held)
        held.append(block)
    flush()
    return chunks


def _overlap(blocks: List[_Block]) -> List[_Block]:
    """The paragraphs at the end of ``blocks`` that the next chunk repeats."""
    kept: List[_Block] = []
    size = 0
    for block in reversed(blocks[1:]):
        size += len(block[3]) + 2
        if size > OVERLAP_CHARS:
            break
        kept.insert(0, block)
    return kept
