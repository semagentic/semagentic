#!/usr/bin/env python3
"""Render semagentic-architecture.md to PDF.

    pip install --break-system-packages weasyprint markdown
    python3 docs/design/build.py

SVG figures are referenced relatively from the markdown and embedded as vectors.
"""
import pathlib
import re
import sys

import markdown
from weasyprint import HTML

HERE = pathlib.Path(__file__).parent
SRC = HERE / "semagentic-architecture.md"
OUT = HERE / "semagentic-architecture.pdf"

CSS = """
@page { size: A4; margin: 14mm 14mm 14mm 14mm;
  @bottom-center { content: counter(page); font: 9pt Helvetica; color:#8a8a8a; } }
@page :first { @bottom-center { content: ""; } }
body { font-family: Georgia, 'Times New Roman', serif; font-size: 8.8pt; line-height: 1.4; color:#1a1a1a; }
h1 { font-family: Helvetica, Arial, sans-serif; font-size: 18pt; line-height:1.25; margin:0 0 4pt; color:#111; }
h2 { font-family: Helvetica, Arial, sans-serif; font-size: 12.5pt; margin:16pt 0 5pt; padding-bottom:4pt;
     border-bottom:1px solid #d8d4cc; color:#111; break-after: avoid; }
h3 { font-family: Helvetica, Arial, sans-serif; font-size: 10.5pt; margin:11pt 0 3pt; color:#333; break-after: avoid; }
h4 { font-family: Helvetica, Arial, sans-serif; font-size: 9.5pt; margin:9pt 0 3pt; color:#333; break-after: avoid; }
p { margin: 0 0 6pt; }
ul, ol { margin: 0 0 6pt; padding-left: 16pt; }
li { margin-bottom: 2pt; }
code { font-family: 'DejaVu Sans Mono', monospace; font-size: 7.8pt; background:#f4f2ee;
       padding:0.5pt 2.5pt; border-radius:2px; }
pre { background:#f7f5f1; border:1px solid #e2ded6; border-left:2.5pt solid #b4532a;
      padding:5pt 7pt; border-radius:3px; margin:0 0 8pt; break-inside: avoid; }
pre code { background:none; padding:0; font-size:7.3pt; line-height:1.35; }
table { border-collapse: collapse; width:100%; margin:0 0 8pt; font-size:7.7pt;
        font-family: Helvetica, Arial, sans-serif; }
tr { break-inside: avoid; }
th { background:#f2efe9; text-align:left; padding:3pt 5pt; border:1px solid #ddd8d0;
     font-weight:bold; color:#222; }
td { padding:3pt 5pt; border:1px solid #e6e2da; vertical-align: top; }
blockquote { margin:0 0 8pt; padding:6pt 10pt; background:#faf7f2;
             border-left:2.5pt solid #b4532a; font-style:italic; break-inside: avoid; }
blockquote p { margin:0; }
img { width:70%; max-width:70%; display:block; margin:6pt auto 3pt; }
hr { border:none; border-top:1px solid #ddd8d0; margin:10pt 0; }
em { color:#5a5a5a; }
.st-done { color:#2e7d32; font-size:10pt; }
.st-part { color:#b4532a; font-size:10pt; }
.st-none { color:#9a958c; font-size:10pt; }
p.caption { text-align:center; font-family:Helvetica,Arial,sans-serif;
   font-size:7.8pt; color:#6a6a6a; margin:0 0 10pt; break-before: avoid; }
p.caption em { font-style:normal; color:#6a6a6a; }
p.subtitle { font-family:Helvetica,Arial,sans-serif; font-size:10.5pt; color:#5a5a5a;
   margin:0 0 12pt; }
h2 + p, h3 + p { break-before: avoid; }
h2#contents + ul { columns: 2; column-gap: 18pt; font-family: Helvetica, Arial, sans-serif;
   font-size: 8pt; line-height: 1.3; }
h2#contents + ul a { color: #1a1a1a; text-decoration: none; }
h2#contents + ul ul { margin: 1pt 0 3pt; }
h2#contents + ul li { margin-bottom: 1pt; break-inside: avoid; }
h2#contents + ul, h2#contents + ul ul { list-style: none; padding-left: 0; }
h2#contents + ul ul { padding-left: 12pt; }
h2#contents + ul > li > a { font-weight: bold; }
"""


def github_slug(value: str, separator: str) -> str:
    """The heading id GitHub gives a heading, so the contents links work in both."""
    value = re.sub(r"[^\w\- ]", "", value.strip().lower())
    return value.replace(" ", separator)


def main() -> int:
    if not SRC.exists():
        print(f"missing {SRC}", file=sys.stderr)
        return 1
    body = markdown.markdown(
        SRC.read_text(encoding="utf-8"),
        extensions=["tables", "fenced_code", "attr_list", "sane_lists", "toc"],
        extension_configs={"toc": {"slugify": github_slug}},
    )
    html = f"<html><head><meta charset='utf-8'><style>{CSS}</style></head><body>{body}</body></html>"
    HTML(string=html, base_url=str(HERE)).write_pdf(OUT)
    print(f"wrote {OUT}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
