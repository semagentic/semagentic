"""Tests for the standalone docs build. No application or Zensical install required."""

from pathlib import Path

import pytest

pytest.importorskip("tomllib", reason="The documentation builder requires Python 3.11 or newer")

from docs.site import build
from docs.site.check import check_site


def test_public_chapters_and_examples(tmp_path):
    build.stage(tmp_path)
    docs = tmp_path / "docs"
    assert (docs / "quickstart/index.md").is_file()
    overview = (docs / "guide/index.md").read_text()
    assert "](install.md#install)" in overview
    assert "](../architecture/index.md)" in overview
    assert "[Requirements](requirements.md" not in overview
    assert "**Contents**" not in build.read(build.GUIDE)
    assert (docs / "examples/map_nav.yaml").read_bytes() == (
        build.ROOT / "playbook/map_nav/map_nav.yaml"
    ).read_bytes()


def test_chat_server_guide_and_protocol_are_connected(tmp_path):
    build.stage(tmp_path)
    docs = tmp_path / "docs"
    config = (tmp_path / "zensical.toml").read_text()
    for path in ("guide/chat-server.md", "chat-server/index.md", "chat-server/protocol.md"):
        assert f'"{path}"' in config
    home = (docs / "chat-server/index.md").read_text()
    assert "../guide/chat-server.md#built-in-hosting" in home
    assert "../guide/chat-server.md#external-hosting" in home
    assert "protocol.md#the-protocol" in home
    guide = (docs / "guide/chat-server.md").read_text()
    assert "../assets/chat_server_builtin.jpg" in guide
    assert "external-hosting" in build.heading_slugs(guide)
    assert "CHAT_SERVER_TOKEN" in guide
    assert "github.com/semagentic/semagentic/releases" not in guide
    protocol = (docs / "chat-server/protocol.md").read_text()
    assert "../architecture/1-the-one-idea.md#17-channels-the-outside-world-as-an-input" in protocol
    assert "[Visitor sign-in](../guide/chat-server.md#visitor-sign-in)" in protocol
    assert "[visitor memory](../guide/memory.md#memory)" in protocol
    assert "UI style guide" not in protocol
    assert "The chat script carries its styles" in protocol


def test_standalone_chat_readme_stays_private(tmp_path):
    build.stage(tmp_path)
    docs = tmp_path / "docs"
    assert not (docs / "chat-server/website.md").exists()
    assert "chat-server/website.md" not in (tmp_path / "zensical.toml").read_text()
    readme = build.read("chat_serv/README.md")
    title = readme.splitlines()[0]
    guide = (docs / "guide/chat-server.md").read_text() + (docs / "guide/memory.md").read_text()
    for detail in ("semagentic-chat.service", "proxy_pass http://", "def chat_identity("):
        assert detail in readme
        assert detail not in guide
    for page in docs.rglob("*.md"):
        text = page.read_text()
        assert title not in text
        assert "chat_serv/README.md" not in text


def test_private_release_link_in_public_guide_is_labelled(tmp_path):
    link = "[Download](https://github.com/semagentic/semagentic/releases)"
    page = build.Page(build.GUIDE, Path("guide/example.md"), link)
    build.render(page, {}, tmp_path)
    assert (tmp_path / page.path).read_text() == "Download (requires repository access)"


def test_architecture_chapters_link_to_sections_and_figures(tmp_path):
    build.stage(tmp_path)
    docs = tmp_path / "docs"
    architecture = docs / "architecture"
    config = (tmp_path / "zensical.toml").read_text()
    assert (architecture / "index.md").exists()
    assert not (architecture / "contents.md").exists()
    for number in range(1, 10):
        (chapter,) = architecture.glob(f"{number}-*.md")
        assert f'"architecture/{chapter.name}"' in config
    first = (architecture / "1-the-one-idea.md").read_text()
    assert "](../chat-server/protocol.md#built-in-hosting)" in first
    assert "[§7.5](7-mechanisms-in-outline.md#75-tool-gateway)" in first
    assert "describes it in full" not in first
    assert "[channels](../guide/channels.md#channels)" in (architecture / "6-packaging-and-distribution.md").read_text()
    assert "`![Day 1 route](media/day1.png)`" in (architecture / "7-mechanisms-in-outline.md").read_text()
    for figure in build.FIGURES:
        assert (docs / "assets" / figure.name).read_bytes() == (build.ROOT / figure).read_bytes()


def test_internal_guides_and_standalone_server_stay_private(tmp_path):
    build.stage(tmp_path)
    docs = tmp_path / "docs"
    assert {p.name for p in docs.iterdir() if p.is_dir()} == {
        "assets", "examples", "guide", "quickstart", "playbooks", "chat-server", "architecture"
    }
    for name in ("designs.md", "relay.md", "style-guide.md", "build.md", "release.md", "documentation.md"):
        assert not list(docs.rglob(name))
    assert not (docs / "assets/02-repo-mapping.svg").exists()
    assert not list(docs.rglob("custom-bubble*"))
    assert not list(docs.rglob("*.zip"))
    assert not list(docs.rglob("*.py"))
    assert not list(docs.rglob("*.js"))


def test_catalog_links_every_public_walkthrough_and_download(tmp_path):
    build.stage(tmp_path)
    docs = tmp_path / "docs"
    catalog = (docs / "playbooks/index.md").read_text()
    config = (tmp_path / "zensical.toml").read_text()
    assert "playbooks/index.md" in config
    for name, slug in build.PLAYBOOKS.items():
        assert f"]({slug}.md)" in catalog
        assert f"playbooks/{slug}.md" in config
        walkthrough = (docs / f"playbooks/{slug}.md").read_text()
        assert "](../assets/" in walkthrough
        filename = f"{name}.yaml"
        assert f'../examples/{filename}){{download="{filename}"}}' in walkthrough
        source = build.ROOT / "playbook" / name / filename
        assert (docs / "examples" / filename).read_bytes() == source.read_bytes()


def test_public_drawings_reach_their_own_walkthroughs(tmp_path):
    build.stage(tmp_path)
    docs = tmp_path / "docs"
    for image in build.PLAYBOOK_IMAGES:
        slug = build.PLAYBOOKS[image.parent.name]
        walkthrough = (docs / f"playbooks/{slug}.md").read_text()
        assert f"](../assets/{image.name})" in walkthrough
        assert (docs / "assets" / image.name).read_bytes() == (build.ROOT / image).read_bytes()
    assert not (docs / "assets/trip-planner-mcp.png").exists()
    assert not (docs / "assets/trip-planner-graph.png").exists()


def test_trip_planner_walkthrough_links_to_the_importable_playbook(tmp_path):
    build.stage(tmp_path)
    docs = tmp_path / "docs"
    walkthrough = (docs / "playbooks/trip-planner-memory.md").read_text()
    assert "playbooks/trip-planner-memory.md" in (docs / "guide/memory.md").read_text()
    source = build.ROOT / "playbook/trip_planner_memory"
    name = "trip_planner_memory.yaml"
    assert f'../examples/{name}){{download="{name}"}}' in walkthrough
    assert (docs / "examples" / name).read_bytes() == (source / name).read_bytes()
    for image in ("trip-return.png", "trip-visitors.png"):
        assert f"../assets/{image}" in walkthrough
        assert (docs / "assets" / image).read_bytes() == (source / image).read_bytes()
    assert not (docs / "examples/trip_planner.yaml").exists()


def test_chat_server_links_resolve_to_the_chapter_and_skip_code_examples(tmp_path, monkeypatch):
    markdown = (
        "# Guide\n\nSee [chat](#chat-server) and [other topics](#other).\n\n"
        "## Chat server\n\n### Hosting\n\nHosting instructions.\n\n"
        "## Other\n\nUse [built-in hosting](#hosting). Example: `[link](#hosting)`."
    )
    monkeypatch.setattr(build, "read", lambda source: markdown)
    overview, chat, other = build.chapters(build.GUIDE, "guide")
    targets = {(build.GUIDE, key): chat.path for key in ("chat-server", "hosting")}
    targets[build.GUIDE, "other"] = other.path
    build.render(overview, targets, tmp_path)
    build.render(other, targets, tmp_path)
    assert "[chat](chat-server.md#chat-server)" in (tmp_path / overview.path).read_text()
    rendered = (tmp_path / other.path).read_text()
    assert "[built-in hosting](chat-server.md#hosting). Example: `[link](#hosting)`." in rendered


def test_examples_are_not_interpreted_as_pages_or_attachments(tmp_path, monkeypatch):
    example = "```markdown\n## Demo\n![Example](private.png)\n```"
    markdown = f"# Guide\n\n## Chapter\n\n{example}\n\n### Topic\n\n`[link](private.md)`"
    monkeypatch.setattr(build, "read", lambda source: markdown)
    _, page = build.chapters(build.GUIDE, "guide")
    build.render(page, {}, tmp_path)
    chapter = (tmp_path / page.path).read_text()
    assert example in chapter
    assert "## Topic" in chapter
    assert "`[link](private.md)`" in chapter


def test_nested_sample_keeps_its_indentation():
    nested = "1. Set up\n\n   ```yaml\n   model:\n     name: demo\n   ```\n\n   Check it.\n2. Run"
    assert build.list_indents(nested) == (
        "1. Set up\n\n    ```yaml\n    model:\n      name: demo\n    ```\n\n    Check it.\n\n2. Run"
    )


def test_unlisted_repository_files_stay_private(tmp_path):
    page = build.Page(build.GUIDE, Path("guide/index.md"), "[source](../../semagentic/__init__.py)")
    with pytest.raises(ValueError, match="unknown public target"):
        build.render(page, {}, tmp_path)
    assert not list(tmp_path.rglob("*"))


def test_check_resolves_relative_links_and_rejects_missing_anchors_and_assets(tmp_path):
    (tmp_path / "chapter").mkdir()
    (tmp_path / "chapter/index.html").write_text('<a href="../#start">Back</a><img src="../figure.svg">')
    (tmp_path / "index.html").write_text('<a href="chapter/">Next</a>')
    with pytest.raises(ValueError, match="#start") as error:
        check_site(tmp_path)
    assert "figure.svg" in str(error.value)
    (tmp_path / "index.html").write_text('<a id="start" href="chapter/">Next</a>')
    (tmp_path / "figure.svg").touch()
    check_site(tmp_path)
