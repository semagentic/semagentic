"""Readable text from an HTML page, for a model to read.

A fetched page is mostly markup, scripts and styles, and the model pays for
every character of it on every step that carries the result. What it needs is
the words, the headings they sit under and the tables stats are kept in, so
that is what is kept. Links are reduced to their text: the URLs would cost more
than the prose around them.
"""

from __future__ import annotations

import re
from html.parser import HTMLParser
from typing import List

# Elements whose content is never prose. ``head`` is not one of them: its end
# tag may be omitted, and skipping it would then skip the whole page. Nothing in
# it but the title holds text.
_SKIPPED = {"script", "style", "noscript", "template", "svg", "canvas", "iframe", "object"}

# Elements that start a new line when they open or close.
_BLOCKS = {
    "address", "article", "aside", "blockquote", "br", "dd", "details", "div", "dl", "dt",
    "fieldset", "figcaption", "figure", "footer", "form", "h1", "h2", "h3", "h4", "h5", "h6",
    "header", "hr", "li", "main", "nav", "ol", "p", "pre", "section", "summary", "table",
    "tbody", "thead", "tfoot", "tr", "ul",
}


class _Extractor(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.parts: List[str] = []
        self.title: List[str] = []
        self._skip = 0
        self._in_title = False
        self._pre = 0
        self._cells_in_row = 0

    def _break(self) -> None:
        # Not straight after a list marker: an item whose text sits in a block
        # of its own still reads on the marker's line.
        if not (self.parts and self.parts[-1] == "- "):
            self.parts.append("\n")

    def handle_starttag(self, tag, attrs) -> None:
        if tag == "title":
            # The page's own title, once. An icon's <title> sits inside a
            # skipped <svg> and names the icon, not the page.
            self._in_title = not self._skip and not self.title
            return
        if tag in _SKIPPED:
            self._skip += 1
            return
        if self._skip:
            return
        if tag in _BLOCKS:
            self._break()
        if tag == "pre":
            self._pre += 1
        elif tag == "li":
            self.parts.append("- ")
        elif len(tag) == 2 and tag[0] == "h" and tag[1] in "123456":
            self.parts.append("#" * int(tag[1]) + " ")
        elif tag == "tr":
            self._cells_in_row = 0
        elif tag in ("td", "th"):
            # Cells on one line, divided, so a row of stats reads as a row.
            if self._cells_in_row:
                self.parts.append(" | ")
            self._cells_in_row += 1

    def handle_startendtag(self, tag, attrs) -> None:
        if tag in _SKIPPED or self._skip:
            return
        if tag in _BLOCKS:
            self._break()

    def handle_endtag(self, tag) -> None:
        if tag == "title":
            self._in_title = False
            return
        if tag in _SKIPPED:
            self._skip = max(0, self._skip - 1)
            return
        if self._skip:
            return
        if tag == "pre":
            self._pre = max(0, self._pre - 1)
        if tag in _BLOCKS:
            self._break()

    def handle_data(self, data) -> None:
        if self._in_title:
            self.title.append(data)
            return
        if self._skip:
            return
        if self._pre:
            self.parts.append(data)
        else:
            self.parts.append(re.sub(r"\s+", " ", data))


def looks_like_html(content_type: str, text: str) -> bool:
    """Whether a response is an HTML page, by its type or, lacking one, its start."""
    ctype = content_type.split(";", 1)[0].strip().lower()
    if ctype in ("text/html", "application/xhtml+xml"):
        return True
    if ctype:
        return False
    head = text.lstrip()[:100].lower()
    return head.startswith("<!doctype html") or head.startswith("<html")


def html_to_text(html: str) -> str:
    """The page's title and readable text, one block per line."""
    parser = _Extractor()
    parser.feed(html)
    parser.close()

    lines = []
    for line in "".join(parser.parts).split("\n"):
        line = line.strip()
        # Each run of blank lines becomes one, so paragraphs stay apart.
        if line or (lines and lines[-1]):
            lines.append(line)
    body = "\n".join(lines).strip()

    title = re.sub(r"\s+", " ", "".join(parser.title)).strip()
    return f"Title: {title}\n\n{body}" if title else body
