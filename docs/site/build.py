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
CHAT_HOME = Path("docs/site/chat-server.md")
PROTOCOL = Path("docs/design/chat-server.md")
ARCHITECTURE = Path("docs/design/semagentic-architecture.md")
FIGURES = {
    ARCHITECTURE.parent / "diagrams/01-reference-architecture.svg",
    ARCHITECTURE.parent / "diagrams/03-process-boundaries.svg",
    ARCHITECTURE.parent / "diagrams/04-edges.svg",
    ARCHITECTURE.parent / "diagrams/05-lifecycle.svg",
}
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
    PLAYBOOK / "trip_planner_memory/trip-memory.png",
    PLAYBOOK / "trip_planner_memory/trip-return.png",
    PLAYBOOK / "trip_planner_memory/trip-visitors.png",
    PLAYBOOK / "apartment/apartment-telegram.png",
    PLAYBOOK / "apartment/apartment-triage.png",
    PLAYBOOK / "apartment/apartment-workflow.png",
    PLAYBOOK / "ask_pg/ask-pg-files.png",
    PLAYBOOK / "ask_pg/ask-pg-index.png",
    PLAYBOOK / "ask_pg/ask-pg-slack.png",
    PLAYBOOK / "ask_pg/ask-pg-upload.png",
    PLAYBOOK / "gameday/gameday-allowed-hosts.png",
    PLAYBOOK / "gameday/gameday-discord.png",
    PLAYBOOK / "gameday/gameday-workflow.png",
    PLAYBOOK / "morning/morning-announcer.png",
    PLAYBOOK / "morning/morning-schedule.png",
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
# These sentences only tell repository readers what another guide contains.
INTERNAL_NOTE = re.compile(
    r"\[(?:memory|relay)\.md\]\(\w+\.md\) (?:describes it in\s+full|gives the full specification)\. *"
    r"|\[designs\.md\]\(designs\.md\) lists the test files and what each\s+holds down\."
    r"|The \[UI style guide\]\(\.\./ui/style-guide\.md\) covers the standalone Chat viewer\s+and the embedded widget\. *"
)
INTERNAL = re.compile(
    r"\[([^\[\]]+)\]\((?:designs\.md|relay\.md|memory\.md)(?:#[^)]*)?\)"
)
PUBLIC_LABELS = {
    "MCP servers": "[MCP servers](../user/users.md#mcp-servers)",
    "built-in sign-in": "[built-in sign-in](../user/users.md#visitor-sign-in)",
    "memory.md": "see [visitor memory](../user/users.md#memory)",
    "Memory §3": "[Visitor sign-in](../user/users.md#visitor-sign-in)",
    "relay.md": "see [channels](../user/users.md#channels)",
}
CHAT_README_LINK = re.compile(r"\[([^\[\]]+)\]\(\.\./\.\./chat_serv/README\.md(?:#[^)]*)?\)")
RELEASE = re.compile(r"\[([^\[\]]+)\]\(https://github\.com/semagentic/semagentic/releases\)")


def slug(title):
    return re.sub(r"[- ]+", "-", re.sub(r"[^\w -]", "", title.strip().lower()))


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
        preface = re.sub(r"^For implementation details, .*\n", "", preface, flags=re.MULTILINE)
    elif source == ARCHITECTURE:
        preface = preface.partition("**How this document relates")[0] + (
            "Start with [the boundaries around each agent](#1-the-one-idea) or "
            "explore the [process topology](#3-process-topology). "
            "See [Designed, not built](#91-designed-not-built) for planned features."
        )
    overview = Page(source, Path(directory, "index.md"), preface.rstrip() + "\n\n")
    pages = [overview]
    for start, end in pairwise(starts):
        title, _, body = text[start + 3 : end].partition("\n")
        name = slug(title)
        if source == ARCHITECTURE and name == "contents":
            continue
        path = Path(directory, name + ".md")
        body = body.rstrip().removesuffix("\n---")
        body = prose(body, lambda s: re.sub(r"^#(?=##+ )", "", s, flags=re.MULTILINE))
        pages.append(Page(source, path, f"# {title}\n{body}\n"))
    return pages


def chat_pages():
    # Replace the repository's related reading and contents list with a public cross-reference.
    intro, heading, body = read(PROTOCOL).partition("\n## ")
    protocol = (
        intro.partition("\n[designs.md]")[0]
        + "\nNumbered sections marked § refer to the [architecture](semagentic-architecture.md).\n"
        + heading + body
    )
    return [
        Page(CHAT_HOME, Path("chat-server/index.md"), read(CHAT_HOME)),
        Page(PROTOCOL, Path("chat-server/protocol.md"), protocol),
    ]


def link_sections(architecture, chat):
    """Resolve numbered references across the split architecture chapters."""
    sections = {}
    for chapter in architecture:
        for heading in HEADING.finditer(chapter.text):
            if heading[1] and (number := re.match(r"(\d+\.\d+) ", heading[2])):
                sections[number[1]] = slug(heading[2])

    def reference(match):
        return f"[{match[0]}]({ARCHITECTURE.name}#{sections[match[1]]})"

    for page in architecture + chat:
        if page.source in (ARCHITECTURE, PROTOCOL):
            page.text = prose(page.text, lambda s: re.sub(r"§(\d+\.\d+)", reference, s))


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
        if src in EXAMPLES or src in PLAYBOOK_IMAGES or src in FIGURES or (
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
        if page.source in (ARCHITECTURE, PROTOCOL):
            text = INTERNAL_NOTE.sub("", text)
            text = INTERNAL.sub(lambda m: PUBLIC_LABELS.get(m[1], m[1]), text)
        # Keep the link labels in the public guides. The standalone README stays private.
        text = CHAT_README_LINK.sub(r"\1", text)
        if page.source == GUIDE:
            text = RELEASE.sub(r"\1 (requires repository access)", text)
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
    chat = chat_pages()
    architecture = chapters(ARCHITECTURE, "architecture")
    link_sections(architecture, chat)
    catalog = PLAYBOOK / "README.md"
    playbooks = [Page(catalog, Path("playbooks/index.md"), read(catalog))]
    for name, slug in PLAYBOOKS.items():
        source = PLAYBOOK / name / "README.md"
        playbooks.append(Page(source, Path("playbooks", slug + ".md"), read(source)))
    pages = [quick, *guide, *playbooks, *chat, *architecture]
    targets = {}
    for page in pages:
        targets.setdefault((page.source, ""), page.path)
        for anchor in heading_slugs(page.text):
            targets[page.source, anchor] = page.path
    for page in pages:
        render(page, targets, docs)

    def paths(section):
        return json.dumps([page.path.as_posix() for page in section])

    nav = f"""
nav = [
  {{ "Home" = "index.md" }},
  {{ "Quick start" = "quickstart/index.md" }},
  {{ "User guide" = {paths(guide)} }},
  {{ "Playbooks" = {paths(playbooks)} }},
  {{ "Chat server" = {paths(chat)} }},
  {{ "Architecture" = {paths(architecture)} }},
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
