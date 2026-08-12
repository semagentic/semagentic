#!/usr/bin/env python3
"""Render semagentic-architecture.md to PDF.

    pip install --break-system-packages weasyprint markdown
    python3 docs/design/build.py

SVG figures are referenced relatively from the markdown and embedded as vectors.
"""
import pathlib
import sys

import markdown
from weasyprint import HTML

HERE = pathlib.Path(__file__).parent
SRC = HERE / "semagentic-architecture.md"
OUT = HERE / "semagentic-architecture.pdf"

CSS = """
@page { size: A4; margin: 20mm 16mm 18mm 16mm;
  @bottom-center { content: counter(page); font: 9pt Helvetica; color:#8a8a8a; } }
@page :first { @bottom-center { content: ""; } }
body { font-family: Georgia, 'Times New Roman', serif; font-size: 10pt; line-height: 1.55; color:#1a1a1a; }
h1 { font-family: Helvetica, Arial, sans-serif; font-size: 21pt; line-height:1.25; margin:0 0 4pt; color:#111; }
h2 { font-family: Helvetica, Arial, sans-serif; font-size: 14pt; margin:22pt 0 6pt; padding-bottom:4pt;
     border-bottom:1px solid #d8d4cc; color:#111; break-after: avoid; }
h3 { font-family: Helvetica, Arial, sans-serif; font-size: 11.5pt; margin:15pt 0 4pt; color:#333; break-after: avoid; }
h4 { font-family: Helvetica, Arial, sans-serif; font-size: 10.5pt; margin:12pt 0 4pt; color:#333; break-after: avoid; }
p { margin: 0 0 8pt; }
ul, ol { margin: 0 0 9pt; padding-left: 16pt; }
li { margin-bottom: 3pt; }
code { font-family: 'DejaVu Sans Mono', monospace; font-size: 8.6pt; background:#f4f2ee;
       padding:0.5pt 2.5pt; border-radius:2px; }
pre { background:#f7f5f1; border:1px solid #e2ded6; border-left:2.5pt solid #b4532a;
      padding:7pt 9pt; border-radius:3px; margin:0 0 10pt; break-inside: avoid; }
pre code { background:none; padding:0; font-size:8.1pt; line-height:1.42; }
table { border-collapse: collapse; width:100%; margin:0 0 11pt; font-size:8.6pt;
        font-family: Helvetica, Arial, sans-serif; break-inside: avoid; }
th { background:#f2efe9; text-align:left; padding:4.5pt 6pt; border:1px solid #ddd8d0;
     font-weight:bold; color:#222; }
td { padding:4.5pt 6pt; border:1px solid #e6e2da; vertical-align: top; }
blockquote { margin:0 0 11pt; padding:8pt 12pt; background:#faf7f2;
             border-left:2.5pt solid #b4532a; font-style:italic; break-inside: avoid; }
blockquote p { margin:0; }
img { width:84%; max-width:84%; display:block; margin:6pt auto 3pt; }
hr { border:none; border-top:1px solid #ddd8d0; margin:16pt 0; }
em { color:#5a5a5a; }
.st-done { color:#2e7d32; font-size:10pt; }
.st-part { color:#b4532a; font-size:10pt; }
.st-none { color:#9a958c; font-size:10pt; }
p.caption { text-align:center; font-family:Helvetica,Arial,sans-serif;
   font-size:8.4pt; color:#6a6a6a; margin:0 0 14pt; break-before: avoid; }
p.caption em { font-style:normal; color:#6a6a6a; }
p.subtitle { font-family:Helvetica,Arial,sans-serif; font-size:10.5pt; color:#5a5a5a;
   margin:0 0 12pt; }
h2 + p, h3 + p { break-before: avoid; }
"""


def main() -> int:
    if not SRC.exists():
        print(f"missing {SRC}", file=sys.stderr)
        return 1
    body = markdown.markdown(
        SRC.read_text(encoding="utf-8"),
        extensions=["tables", "fenced_code", "attr_list", "sane_lists"],
    )
    html = f"<html><head><meta charset='utf-8'><style>{CSS}</style></head><body>{body}</body></html>"
    HTML(string=html, base_url=str(HERE)).write_pdf(OUT)
    print(f"wrote {OUT}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
