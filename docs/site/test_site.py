"""Tests for the standalone docs build. No application or Zensical install required."""

import struct
from pathlib import Path
from urllib.parse import urlsplit

import pytest

tomllib = pytest.importorskip("tomllib", reason="The documentation builder requires Python 3.11 or newer")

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


def test_social_preview_is_a_wide_png(tmp_path):
    build.stage(tmp_path)
    image = (tmp_path / "docs/assets/social.png").read_bytes()
    assert image.startswith(b"\x89PNG\r\n\x1a\n")
    assert struct.unpack(">II", image[16:24]) == (1200, 630)


def test_only_the_user_guide_chat_server_chapter_is_public(tmp_path):
    build.stage(tmp_path)
    docs = tmp_path / "docs"
    config = (tmp_path / "zensical.toml").read_text()
    assert '"guide/chat-server.md"' in config
    assert '"Chat server"' not in config
    assert '"chat-server/' not in config
    assert not (docs / "chat-server").exists()
    guide = (docs / "guide/chat-server.md").read_text()
    assert "../assets/chat_server_builtin.jpg" in guide
    assert "built-in-hosting" in build.heading_slugs(guide)
    assert "external-hosting" in build.heading_slugs(guide)
    assert "CHAT_SERVER_TOKEN" in guide
    assert "github.com/semagentic/semagentic/releases" not in guide


def test_standalone_chat_readme_and_protocol_stay_private(tmp_path):
    build.stage(tmp_path)
    docs = tmp_path / "docs"
    readme = build.read("chat_serv/README.md")
    protocol = build.read("docs/design/chat-server.md")
    public = "\n".join(page.read_text() for page in docs.rglob("*.md"))
    assert "chat_serv/README.md" not in public
    for source, details in (
        (readme, ("semagentic-chat.service", "proxy_pass http://", "def chat_identity(")),
        (protocol, ("Building a chat server: a checklist",)),
    ):
        assert source.splitlines()[0] not in public
        for detail in details:
            assert detail in source
            assert detail not in public


def test_private_release_link_in_public_guide_is_labelled(tmp_path):
    link = "[Download](https://github.com/semagentic/semagentic/releases)"
    page = build.Page(build.GUIDE, Path("guide/example.md"), link)
    build.render(page, {}, tmp_path)
    assert (tmp_path / page.path).read_text() == "Download (requires repository access)"


def test_architecture_chapters_link_to_sections_and_figures(tmp_path):
    build.stage(tmp_path)
    docs = tmp_path / "docs"
    architecture = docs / "architecture"
    nav = tomllib.loads((tmp_path / "zensical.toml").read_text())["project"]["nav"]
    pages = [docs / path for section in nav for path in section.get("Architecture", [])]
    overview, *chapters = pages
    assert overview == architecture / "index.md"
    assert set(pages) == set(architecture.glob("*.md"))
    assert not (architecture / "contents.md").exists()
    assert [int(page.stem.partition("-")[0]) for page in chapters] == list(range(1, 10))

    sections = set()
    assets = set()
    for page in pages:
        for href in build.LINK.findall(build.CODE.sub("", page.read_text())):
            link = urlsplit(href)
            if link.scheme or link.netloc:
                continue
            target = (page.parent / link.path).resolve() if link.path else page
            assert target.is_file(), (page, href)
            if link.fragment:
                assert link.fragment in build.heading_slugs(target.read_text()), (page, href)
                if target != page:
                    sections.add((page, target))
            if target.parent == docs / "assets":
                assets.add(target)

    assert any(source == overview and target in chapters for source, target in sections)
    assert any(source in chapters and target in chapters for source, target in sections)
    assert any(target.parent == docs / "guide" for _, target in sections)
    for figure in build.FIGURES:
        asset = docs / "assets" / figure.name
        assert asset in assets
        assert asset.read_bytes() == (build.ROOT / figure).read_bytes()


def test_internal_guides_and_standalone_server_stay_private(tmp_path):
    build.stage(tmp_path)
    docs = tmp_path / "docs"
    assert {p.name for p in docs.iterdir() if p.is_dir()} == {
        "assets", "examples", "guide", "quickstart", "playbooks", "architecture"
    }
    for name in ("designs.md", "relay.md", "style-guide.md", "build.md", "release.md", "documentation.md"):
        assert not list(docs.rglob(name))
    assert not (docs / "assets/02-repo-mapping.svg").exists()
    assert not list(docs.rglob("custom-bubble*"))
    assert not list(docs.rglob("open_issues.cmd"))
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


def test_check_requires_absolute_social_images_on_canonical_pages(tmp_path):
    page = tmp_path / "index.html"
    canonical = '<link rel="canonical" href="https://docs.example.org/">'
    page.write_text(canonical)
    with pytest.raises(ValueError, match="og:image"):
        check_site(tmp_path)

    image = "https://docs.example.org/preview.png"
    tags = canonical + f'<meta property="og:image" content="{image}">'
    page.write_text(tags + '<meta name="twitter:image" content="/preview.png">')
    (tmp_path / "preview.png").touch()
    with pytest.raises(ValueError, match="twitter:image"):
        check_site(tmp_path)

    page.write_text(tags + f'<meta name="twitter:image" content="{image}">')
    check_site(tmp_path)
    (tmp_path / "preview.png").unlink()
    with pytest.raises(ValueError, match="preview.png"):
        check_site(tmp_path)
