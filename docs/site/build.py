# /// script
# requires-python = ">=3.11"
# dependencies = ["zensical==0.1.7", "zensical-ui==0.0.46"]
# ///
"""Build the public documentation with `uv run docs/site/build.py`. Only staged files reach the site."""

import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from dataclasses import dataclass
from itertools import pairwise
from pathlib import Path

import tomllib

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
OUTPUT = ROOT / "build/docs"
QUICK = Path("docs/user/quickstart.md")
GUIDE = Path("docs/user/users.md")
PLAYBOOK = Path("playbook")
PLAYBOOKS = {
    "trip_planner_memory": "trip-planner-memory",
    "map_nav": "map-navigator",
    "apartment": "apartment-manager",
    "ask_pg": "ask-pg",
    "gameday": "gameday",
    "morning": "morning-news",
}
PLAYBOOK_IMAGES = {
    PLAYBOOK / "trip_planner_memory/trip-return.png",
    PLAYBOOK / "trip_planner_memory/trip-visitors.png",
    PLAYBOOK / "apartment/apartment.png",
    PLAYBOOK / "gameday/gameday.png",
    PLAYBOOK / "morning/morning.png",
}
EXAMPLES = {
    *(PLAYBOOK / name / f"{name}.yaml" for name in PLAYBOOKS),
    Path("semagentic/known_models.yaml"),
    Path("sh/serve_qwen3_6_35b.sh"),
}
VERSION = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))["project"]["version"]
# Only rewrite prose. Code samples include both headings and example image links.
FENCE = r"^ *```[^\n]*\n.*?^ *``` *$"
HEADING = re.compile(FENCE + r"|^(#{1,6}) ([^\n]+)$", re.MULTILINE | re.DOTALL)
CODE = re.compile(FENCE + r"|`[^`\n]+`", re.MULTILINE | re.DOTALL)
LINK = re.compile(r"\]\(([^)\s]*)\)")
INTERNAL = re.compile(r"\[([^\[\]]+)\]\(\.\./\.\./chat_serv/README\.md(?:#[^)]*)?\)")


def slug(title):
    return re.sub(r"[^\w -]", "", title.strip().lower()).replace(" ", "-")


def read(source):
    return (ROOT / source).read_text(encoding="utf-8")


def heading_slugs(text):
    return {slug(m[2]) for m in HEADING.finditer(text) if m[1]}


@dataclass
class Page:
    source: Path
    path: Path
    text: str


def chapters(source, directory):
    """Split at second-level headings, leaving the editor's Markdown unchanged."""
    text = read(source)
    starts = [m.start() for m in HEADING.finditer(text) if m[1] == "##"] + [len(text)]
    preface = text[: starts[0]]
    if source == GUIDE:
        preface = preface.split("**Contents**")[0].split("For implementation details")[0]
    overview = Page(source, Path(directory, "index.md"), preface.rstrip() + "\n\n")
    pages = [overview]
    omitted = set()
    for start, end in pairwise(starts):
        title, _, body = text[start + 3 : end].partition("\n")
        name = slug(title)
        if source == GUIDE and name == "chat-server":
            omitted.update(heading_slugs(text[start:end]))
            continue
        path = Path(directory, name + ".md")
        overview.text += f"- [{title}](#{name})\n"
        body = body.rstrip().removesuffix("\n---")
        body = prose(body, lambda s: re.sub(r"^#(?=##+ )", "", s, flags=re.MULTILINE))
        pages.append(Page(source, path, f"# {title}\n{body}\n"))
    if omitted:
        # References to the excluded chapter and its subsections remain readable as text.
        links = re.compile(r"\[([^\[\]]+)\]\(#(?:" + "|".join(omitted) + r")\)")
        for page in pages:
            page.text = prose(page.text, lambda s: links.sub(r"\1", s))
    return pages


def prose(text, transform):
    result, end = [], 0
    for match in CODE.finditer(text):
        result.extend((transform(text[end : match.start()]), match.group()))
        end = match.end()
    return "".join(result) + transform(text[end:])


def list_indents(text):
    """Python Markdown requires four spaces for GitHub's two- and three-space continuations."""

    def indent(match):
        block = match[0]
        if block.startswith("    ") or not block.startswith("  "):
            return block
        # Shift nested fences as a unit to keep the sample's indentation intact.
        prefix = "   " if block.startswith("   ") else "  "
        return re.sub("^" + prefix, "    ", block, flags=re.MULTILINE)

    flags = re.MULTILINE | re.DOTALL
    text = re.sub(FENCE + r"|^ {2,3}(?=\S)", indent, text, flags=flags)
    # Separate a continuation paragraph from the next item, outside code examples.
    return re.sub(
        FENCE + r"|(^    \S[^\n]*\n)(?=(?:\d+\.|-) )",
        lambda m: m[0] + "\n" if m[1] else m[0],
        text,
        flags=flags,
    )


def copy_asset(source, dest):
    path = ROOT / source
    if path.resolve() != path or not path.is_file():
        raise ValueError(f"Expected a regular file at {source}")
    dest.parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(path, dest)


def render(page, targets, docs):
    def link(match):
        url = match[1]
        if url.startswith(("https://", "http://", "mailto:")):
            return match[0]
        file, _, anchor = url.partition("#")
        src = Path(os.path.normpath(page.source.parent / file)) if file else page.source
        if src in EXAMPLES or src in PLAYBOOK_IMAGES or (
            src.parent == Path("docs/user/images") and src.suffix in {".jpg", ".png", ".svg"}
        ):
            path = Path("assets" if src not in EXAMPLES else "examples", src.name)
            copy_asset(src, docs / path)
        else:
            try:
                path = targets[src, anchor]
            except KeyError:
                raise ValueError(f"{page.source}: unknown public target {url}") from None
        relative = Path(os.path.relpath(path, page.path.parent)).as_posix()
        if anchor:
            relative = ("" if path == page.path else relative) + "#" + anchor
        download = f'{{download="{src.name}"}}' if src in EXAMPLES else ""
        return f"]({relative}){download}"

    def transform(text):
        # Retain references to repository-only documents as text.
        text = INTERNAL.sub(r"\1", text)
        return LINK.sub(link, text)

    text = prose(list_indents(page.text), transform)
    dest = docs / page.path
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_text(text, encoding="utf-8", newline="\n")


def stage(work):
    docs = work / "docs"
    assets = docs / "assets"
    assets.mkdir(parents=True)
    for name in ("inter.woff2", "jetbrains-mono.woff2"):
        copy_asset(Path("semagentic/web", name), assets / name)
    for name in ("docs.css", "mark.svg", "workflow.svg"):
        copy_asset(Path("docs/site", name), assets / name)
    notices = read("NOTICE.md").split("## Inter and JetBrains Mono")[1].split("\n## ")[0]
    (assets / "fonts.txt").write_text(notices.strip() + "\n", encoding="utf-8")
    shutil.copytree(HERE / "theme", work / "theme")
    (docs / "index.md").write_text(
        "---\nlanding: true\nhide: [navigation, toc, footer]\n---\n# Semagentic docs\n", encoding="utf-8"
    )

    quick = Page(QUICK, Path("quickstart/index.md"), read(QUICK))
    guide = chapters(GUIDE, "guide")
    catalog = PLAYBOOK / "README.md"
    playbooks = [Page(catalog, Path("playbooks/index.md"), read(catalog))]
    for name, slug in PLAYBOOKS.items():
        source = PLAYBOOK / name / "README.md"
        playbooks.append(Page(source, Path("playbooks", slug + ".md"), read(source)))
    pages = [quick, *guide, *playbooks]
    targets = {}
    for page in pages:
        targets.setdefault((page.source, ""), page.path)
        for anchor in heading_slugs(page.text):
            targets[page.source, anchor] = page.path
    for page in pages:
        render(page, targets, docs)

    guide_paths = json.dumps([page.path.as_posix() for page in guide])
    playbook_paths = json.dumps([page.path.as_posix() for page in playbooks])
    nav = f"""
nav = [
  {{ "Home" = "index.md" }},
  {{ "Quick start" = "quickstart/index.md" }},
  {{ "User guide" = {guide_paths} }},
  {{ "Playbooks" = {playbook_paths} }},
]
[project.extra]
release = "{VERSION}"
"""
    config = (HERE / "zensical.toml").read_text().replace("[project.theme]", nav + "\n[project.theme]")
    (work / "zensical.toml").write_text(config, encoding="utf-8")


def main():
    from check import check_site

    OUTPUT.parent.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(dir=OUTPUT.parent) as tmp:
        work = Path(tmp)
        stage(work)
        subprocess.run([sys.executable, "-m", "zensical", "build", "--strict"], cwd=work, check=True)
        check_site(work / "site")
        if OUTPUT.exists():
            shutil.rmtree(OUTPUT)
        (work / "site").rename(OUTPUT)
    print(f"Documentation ready in {OUTPUT}")


if __name__ == "__main__":
    main()
